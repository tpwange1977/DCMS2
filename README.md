# DCMS2
DC Management System 2

## `netbox_idcp_movein` plugin

IDCP Move-in / Provisioning module — a NetBox plugin that adds a `RackCluster`
overlay, scope-driven shared `Resource` capacity validation, `SubnetAffinityGroup`
(SAG) bound IP allocation, and a guarded `MoveIn` state machine with reservation
locks against coupled-rack oversubscription.

See `netbox_idcp_movein/README_SPEC.md` for the authoritative spec.

### Layout
- `netbox_idcp_movein/models.py` — Django / NetBox models
- `netbox_idcp_movein/validation.py` — capacity + IP + reservation engine and state machine
- `netbox_idcp_movein/coupling_profiles.yaml` — default coupling profile templates
- `netbox_idcp_movein/migrations/` — schema + seed migrations
- `netbox_idcp_movein/tests/` — unit tests (`pytest`)

### Tests
```
python -m pytest netbox_idcp_movein/tests/ -q
```
