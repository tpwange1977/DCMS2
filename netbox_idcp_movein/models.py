"""
IDCP Move-in / Provisioning — NetBox plugin models.

Aligns with NetBox style (NetBoxModel base for change-logging / custom fields).
Falls back to plain django.db.models.Model when NetBox is not installed
so the package can be imported and unit-tested in isolation.

Reuses NetBox native: dcim.Rack / dcim.Device / dcim.Interface,
ipam.Prefix / ipam.IPAddress / ipam.VLAN. This file only adds the overlay.
"""
from django.core.exceptions import ValidationError
from django.db import models

try:
    from netbox.models import NetBoxModel as BaseModel  # NetBox env
except Exception:  # pragma: no cover - non-NetBox fallback
    BaseModel = models.Model


# ---------------------------------------------------------------------------
# Choices
# ---------------------------------------------------------------------------
class Scope(models.TextChoices):
    RACK = "rack", "Rack"
    RACK_CLUSTER = "rack_cluster", "Rack Cluster"
    ROW = "row", "Row (Location)"
    STORAGE_DOMAIN = "storage_domain", "Storage Domain"


class ResourceType(models.TextChoices):
    POWER = "power", "Power (PDU/Busbar)"
    COOLING = "cooling", "Cooling (CDU)"
    NETWORK = "network", "Network (ToR)"


class RedundancyMode(models.TextChoices):
    N = "N", "N (no redundancy)"
    N_PLUS_1 = "N+1", "N+1"
    TWO_N = "2N", "2N"


class SAGRole(models.TextChoices):
    MGMT = "mgmt", "Management (OOB/BMC)"
    STORAGE = "storage", "Storage data"
    DATA = "data", "Production data"


class MoveInState(models.TextChoices):
    PLANNED = "planned", "Planned"
    RESERVED = "reserved", "Reserved"
    RACKED = "racked", "Racked"
    CABLED = "cabled", "Cabled"
    IP_ALLOCATED = "ip_allocated", "IP Allocated"
    COMMISSIONING = "commissioning", "Commissioning"
    ACTIVE = "active", "Active"
    DECOMMISSIONING = "decommissioning", "Decommissioning"
    REMOVED = "removed", "Removed"


# Allowed forward transitions (and cancel/failure edges) for MoveIn state machine.
MOVEIN_TRANSITIONS = {
    MoveInState.PLANNED: {MoveInState.RESERVED},
    MoveInState.RESERVED: {MoveInState.RACKED, MoveInState.PLANNED},
    MoveInState.RACKED: {MoveInState.CABLED},
    MoveInState.CABLED: {MoveInState.IP_ALLOCATED},
    MoveInState.IP_ALLOCATED: {MoveInState.COMMISSIONING},
    MoveInState.COMMISSIONING: {MoveInState.ACTIVE, MoveInState.CABLED},
    MoveInState.ACTIVE: {MoveInState.DECOMMISSIONING},
    MoveInState.DECOMMISSIONING: {MoveInState.REMOVED},
    MoveInState.REMOVED: set(),
}


# ---------------------------------------------------------------------------
# Coupling profile & rack cluster
# ---------------------------------------------------------------------------
class CouplingProfile(BaseModel):
    """Coupling template: default scope per plane (Resource / SAG can still override)."""
    name = models.CharField(max_length=100, unique=True)
    power_scope = models.CharField(max_length=20, choices=Scope.choices, default=Scope.RACK)
    cooling_scope = models.CharField(max_length=20, choices=Scope.choices, default=Scope.RACK)
    network_scope = models.CharField(max_length=20, choices=Scope.choices, default=Scope.RACK)
    mgmt_subnet_scope = models.CharField(max_length=20, choices=Scope.choices, default=Scope.RACK)
    description = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class RackCluster(BaseModel):
    """Coupled rack unit / fault domain. member_count defaults to 2; N is allowed."""
    name = models.CharField(max_length=100)
    location = models.ForeignKey(
        "dcim.Location", on_delete=models.PROTECT, related_name="rack_clusters",
    )
    member_count = models.PositiveSmallIntegerField(default=2)
    coupling_profile = models.ForeignKey(
        CouplingProfile, on_delete=models.PROTECT, related_name="clusters",
    )
    seismic_anchoring = models.BooleanField(default=False)
    combined_weight_limit_kg = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
    )

    class Meta:
        ordering = ["location", "name"]
        unique_together = [("location", "name")]

    def __str__(self):
        return self.name

    def member_racks(self):
        return [m.rack for m in self.memberships.select_related("rack")]


class RackClusterMembership(BaseModel):
    """Rack <-> Cluster binding. A rack belongs to at most one cluster."""
    rack = models.OneToOneField(
        "dcim.Rack", on_delete=models.CASCADE, related_name="cluster_membership",
    )
    cluster = models.ForeignKey(
        RackCluster, on_delete=models.CASCADE, related_name="memberships",
    )
    cluster_role = models.CharField(max_length=8, help_text="A / B / ...")

    class Meta:
        unique_together = [("cluster", "cluster_role")]


# ---------------------------------------------------------------------------
# Shared infrastructure Resource
# ---------------------------------------------------------------------------
class Resource(BaseModel):
    """
    Shared infrastructure (CDU / busbar / PDU / ToR).
    sharing_scope drives aggregation range during capacity validation.
    anchor is one-of (rack | cluster | location) matching the scope.
    """
    name = models.CharField(max_length=100)
    resource_type = models.CharField(max_length=20, choices=ResourceType.choices)
    capacity = models.DecimalField(
        max_digits=12, decimal_places=3,
        help_text="power/cooling: kW; network: port count",
    )
    unit = models.CharField(max_length=16, default="kW")
    redundancy_mode = models.CharField(
        max_length=8, choices=RedundancyMode.choices, default=RedundancyMode.N,
    )
    redundancy_units = models.PositiveSmallIntegerField(
        default=1, help_text="k value for N+1",
    )
    sharing_scope = models.CharField(max_length=20, choices=Scope.choices)

    anchor_rack = models.ForeignKey(
        "dcim.Rack", null=True, blank=True, on_delete=models.CASCADE,
        related_name="resources",
    )
    anchor_cluster = models.ForeignKey(
        RackCluster, null=True, blank=True, on_delete=models.CASCADE,
        related_name="resources",
    )
    anchor_location = models.ForeignKey(
        "dcim.Location", null=True, blank=True, on_delete=models.CASCADE,
        related_name="resources",
    )

    class Meta:
        ordering = ["resource_type", "name"]

    def __str__(self):
        return f"{self.name} ({self.resource_type}, {self.sharing_scope})"

    def clean(self):
        anchors = [self.anchor_rack, self.anchor_cluster, self.anchor_location]
        if sum(a is not None for a in anchors) != 1:
            raise ValidationError(
                "Resource must have exactly one anchor matching its sharing_scope.",
            )
        mapping = {
            Scope.RACK: self.anchor_rack,
            Scope.RACK_CLUSTER: self.anchor_cluster,
            Scope.ROW: self.anchor_location,
        }
        expected = mapping.get(self.sharing_scope)
        if expected is None:
            raise ValidationError(
                f"sharing_scope={self.sharing_scope} does not match the configured anchor.",
            )


class DeviceDemand(BaseModel):
    """Device demand against a Resource (kW, ports, ...)."""
    device = models.ForeignKey(
        "dcim.Device", on_delete=models.CASCADE, related_name="resource_demands",
    )
    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, related_name="demands",
    )
    demand = models.DecimalField(max_digits=12, decimal_places=3)

    class Meta:
        unique_together = [("device", "resource")]


# ---------------------------------------------------------------------------
# Subnet Affinity Group
# ---------------------------------------------------------------------------
class SubnetAffinityGroup(BaseModel):
    """Same-subnet binding: role + scope -> unique Prefix."""
    name = models.CharField(max_length=100)
    role = models.CharField(max_length=16, choices=SAGRole.choices)
    scope = models.CharField(max_length=20, choices=Scope.choices)
    prefix = models.ForeignKey(
        "ipam.Prefix", on_delete=models.PROTECT, related_name="affinity_groups",
    )

    anchor_rack = models.ForeignKey(
        "dcim.Rack", null=True, blank=True, on_delete=models.CASCADE, related_name="sags",
    )
    anchor_cluster = models.ForeignKey(
        RackCluster, null=True, blank=True, on_delete=models.CASCADE, related_name="sags",
    )
    storage_domain = models.CharField(
        max_length=100, blank=True, help_text="used when scope=storage_domain",
    )

    def __str__(self):
        return f"{self.name} [{self.role}/{self.scope}] -> {self.prefix}"


class SAGMembership(BaseModel):
    device = models.ForeignKey(
        "dcim.Device", on_delete=models.CASCADE, related_name="sag_memberships",
    )
    sag = models.ForeignKey(
        SubnetAffinityGroup, on_delete=models.CASCADE, related_name="members",
    )

    class Meta:
        unique_together = [("device", "sag")]


# ---------------------------------------------------------------------------
# Move-in transaction / reservation lock
# ---------------------------------------------------------------------------
class MoveIn(BaseModel):
    device = models.OneToOneField(
        "dcim.Device", on_delete=models.CASCADE, related_name="movein",
    )
    state = models.CharField(
        max_length=20, choices=MoveInState.choices, default=MoveInState.PLANNED,
    )
    target_rack = models.ForeignKey(
        "dcim.Rack", on_delete=models.PROTECT, related_name="moveins",
    )
    requester = models.CharField(max_length=100, blank=True)
    planned_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"MoveIn<{self.device}> {self.state}"

    def can_transition_to(self, new_state: str) -> bool:
        return new_state in MOVEIN_TRANSITIONS.get(self.state, set())


class ResourceReservation(BaseModel):
    """Reservation lock against oversubscription. scope_key = '{scope}:{anchor_id}'."""
    resource = models.ForeignKey(
        Resource, on_delete=models.CASCADE, related_name="reservations",
    )
    movein = models.ForeignKey(
        MoveIn, on_delete=models.CASCADE, related_name="reservations",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=3)
    scope_key = models.CharField(max_length=64, db_index=True)

    class Meta:
        unique_together = [("resource", "movein")]
