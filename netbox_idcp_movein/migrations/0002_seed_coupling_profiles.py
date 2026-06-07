"""Seed CouplingProfile rows from coupling_profiles.yaml."""
from pathlib import Path

from django.db import migrations


def load_yaml(path):
    try:
        import yaml
    except ImportError:  # pragma: no cover
        return None
    return yaml.safe_load(path.read_text())


def seed(apps, schema_editor):
    CouplingProfile = apps.get_model("netbox_idcp_movein", "CouplingProfile")
    data = load_yaml(Path(__file__).resolve().parent.parent / "coupling_profiles.yaml")
    if not data:
        return
    for entry in data.get("coupling_profiles", []):
        CouplingProfile.objects.update_or_create(
            name=entry["name"],
            defaults={
                "power_scope": entry["power_scope"],
                "cooling_scope": entry["cooling_scope"],
                "network_scope": entry["network_scope"],
                "mgmt_subnet_scope": entry["mgmt_subnet_scope"],
                "description": entry.get("description", ""),
            },
        )


def unseed(apps, schema_editor):
    CouplingProfile = apps.get_model("netbox_idcp_movein", "CouplingProfile")
    CouplingProfile.objects.filter(
        name__in=["fully_shared", "independent", "shared_cooling_only", "ai_liquid_pair"],
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("netbox_idcp_movein", "0001_initial"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
