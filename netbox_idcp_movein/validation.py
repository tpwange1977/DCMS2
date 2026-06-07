"""
IDCP Move-in validation engine — capacity (scope-driven) + same-subnet IP +
reservation locks.

The engine only inspects Resource.sharing_scope and never hardcodes
single-rack vs. coupled-rack branches; new coupling styles ship as data,
not code.
"""
from __future__ import annotations

from decimal import Decimal


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------
class CapacityExceeded(Exception):
    def __init__(self, resource, demand, usable):
        self.resource, self.demand, self.usable = resource, demand, usable
        super().__init__(
            f"{resource} exceeds capacity: demand {demand} > usable {usable}"
        )


class SubnetExhausted(Exception):
    pass


class SubnetAffinityViolation(Exception):
    pass


class IllegalTransition(Exception):
    pass


# ---------------------------------------------------------------------------
# Redundancy factor
# ---------------------------------------------------------------------------
def redundancy_factor(mode: str, k: int) -> Decimal:
    if mode == "N":
        return Decimal("1.0")
    if mode == "N+1":
        if not k or k <= 1:
            return Decimal("0")
        return Decimal(k - 1) / Decimal(k)
    if mode == "2N":
        return Decimal("0.5")
    raise ValueError(f"unknown redundancy_mode: {mode}")


# ---------------------------------------------------------------------------
# scope -> device set
# ---------------------------------------------------------------------------
def gather_devices(resource):
    """Return the devices aggregated under Resource.sharing_scope."""
    from dcim.models import Device  # NetBox

    scope = resource.sharing_scope
    if scope == "rack":
        return Device.objects.filter(rack=resource.anchor_rack)
    if scope == "rack_cluster":
        rack_ids = [m.rack_id for m in resource.anchor_cluster.memberships.all()]
        return Device.objects.filter(rack_id__in=rack_ids)
    if scope == "row":
        return Device.objects.filter(location=resource.anchor_location)
    raise ValueError(f"capacity validation does not support scope: {scope}")


def scope_key(resource) -> str:
    anchor = {
        "rack": resource.anchor_rack_id,
        "rack_cluster": resource.anchor_cluster_id,
        "row": resource.anchor_location_id,
    }[resource.sharing_scope]
    return f"{resource.sharing_scope}:{anchor}"


# ---------------------------------------------------------------------------
# 5.1 + 5.3 capacity validation (existing demand + existing reservations + this)
# ---------------------------------------------------------------------------
def validate_capacity(movein, *, use_reservations: bool = True):
    """Validate every Resource the move-in device touches."""
    from .models import DeviceDemand, ResourceReservation

    device = movein.device
    for d in DeviceDemand.objects.filter(device=device).select_related("resource"):
        res = d.resource
        members = gather_devices(res)

        existing = DeviceDemand.objects.filter(
            resource=res, device__in=members,
        ).exclude(device=device)
        total = sum((x.demand for x in existing), Decimal("0")) + d.demand

        if use_reservations:
            held = ResourceReservation.objects.filter(
                resource=res, scope_key=scope_key(res),
            ).exclude(movein=movein)
            total += sum((r.amount for r in held), Decimal("0"))

        usable = Decimal(res.capacity) * redundancy_factor(
            res.redundancy_mode, res.redundancy_units,
        )
        if total > usable:
            raise CapacityExceeded(res, total, usable)
    return True


def place_reservations(movein):
    """planned -> reserved: lock down resources after capacity passes."""
    from .models import DeviceDemand, ResourceReservation

    validate_capacity(movein, use_reservations=True)
    for d in DeviceDemand.objects.filter(device=movein.device).select_related("resource"):
        ResourceReservation.objects.update_or_create(
            resource=d.resource, movein=movein,
            defaults={"amount": d.demand, "scope_key": scope_key(d.resource)},
        )


def release_reservations(movein):
    """Release reservations on cancel / decommission."""
    movein.reservations.all().delete()


# ---------------------------------------------------------------------------
# 5.2 Same-subnet IP allocation
# ---------------------------------------------------------------------------
def resolve_sag(device, iface_role: str):
    """role + scope -> unique SAG."""
    sags = device.sag_memberships.select_related("sag").all()
    matches = [m.sag for m in sags if m.sag.role == iface_role]
    if len(matches) != 1:
        raise SubnetAffinityViolation(
            f"{device} role={iface_role} must map to exactly one SAG, got {len(matches)}.",
        )
    return matches[0]


def allocate_ip(device, interface, iface_role: str):
    """
    Allocate an IP from the SAG's bound Prefix; enforce the same-subnet invariant.
    Caller should treat utilization >= 0.80 as a warning; >= 0.95 raises.
    """
    import ipaddress

    from ipam.models import IPAddress  # NetBox

    sag = resolve_sag(device, iface_role)
    prefix = sag.prefix
    net = ipaddress.ip_network(str(prefix.prefix))

    if prefix_utilization(prefix) >= 0.95:
        raise SubnetExhausted(
            f"Prefix {prefix.prefix} >= 95% utilized; refusing to allocate.",
        )

    used = {
        str(ip.address.ip)
        for ip in IPAddress.objects.filter(address__net_contained=str(prefix.prefix))
    }
    reserved = {
        str(net.network_address),
        str(net.broadcast_address),
        str(net.network_address + 1),  # gateway
    }

    for host in net.hosts():
        cand = str(host)
        if cand in used or cand in reserved:
            continue
        assert ipaddress.ip_address(cand) in net, "same-subnet invariant violated"
        ip = IPAddress(address=f"{cand}/{net.prefixlen}", assigned_object=interface)
        ip.save()
        return ip

    raise SubnetExhausted(
        f"Prefix {prefix.prefix} has no free address (same-subnet constraint).",
    )


def prefix_utilization(prefix) -> float:
    import ipaddress

    from ipam.models import IPAddress

    net = ipaddress.ip_network(str(prefix.prefix))
    usable = max(net.num_addresses - 3, 1)  # minus network/broadcast/gateway
    used = IPAddress.objects.filter(address__net_contained=str(prefix.prefix)).count()
    return used / usable


# ---------------------------------------------------------------------------
# Move-in state machine driver
# ---------------------------------------------------------------------------
def transition(movein, new_state: str):
    """Drive a MoveIn through a guarded transition. Persists the new state."""
    from .models import MoveInState, MOVEIN_TRANSITIONS

    if new_state not in MOVEIN_TRANSITIONS.get(movein.state, set()):
        raise IllegalTransition(f"{movein.state} -> {new_state} is not allowed")

    if new_state == MoveInState.RESERVED:
        place_reservations(movein)
    elif new_state == MoveInState.PLANNED:
        release_reservations(movein)
    elif new_state == MoveInState.COMMISSIONING:
        validate_capacity(movein, use_reservations=False)
    elif new_state == MoveInState.ACTIVE:
        validate_capacity(movein, use_reservations=False)
    elif new_state == MoveInState.REMOVED:
        release_reservations(movein)

    movein.state = new_state
    movein.save(update_fields=["state"])
    return movein


# ---------------------------------------------------------------------------
# lint: shared cooling single point of failure
# ---------------------------------------------------------------------------
def lint_cooling_redundancy(resource) -> list:
    warnings = []
    if (resource.resource_type == "cooling"
            and resource.sharing_scope == "rack_cluster"
            and resource.redundancy_mode == "N"):
        warnings.append(
            f"{resource}: shared cooling (rack_cluster) is N (no redundancy); "
            f"a CDU failure takes down the whole cluster. Use N+1.",
        )
    return warnings
