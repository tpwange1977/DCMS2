"""IDCP Move-in / Provisioning NetBox plugin.

Implements RackCluster-aware capacity validation, SAG-bound IP allocation,
and reservation locks per README_SPEC.md.
"""
try:
    from netbox.plugins import PluginConfig
except Exception:  # pragma: no cover - non-NetBox env
    PluginConfig = object


class IDCPMoveinConfig(PluginConfig):
    name = "netbox_idcp_movein"
    verbose_name = "IDCP Move-in / Provisioning"
    description = "RackCluster, shared resources, SAG IP allocation, move-in state machine."
    version = "0.1.0"
    base_url = "idcp-movein"
    min_version = "3.5.0"


config = IDCPMoveinConfig
