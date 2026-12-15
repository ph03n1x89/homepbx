import copy
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PROVIDERS = REPO / "providers"


@pytest.fixture
def telekom_sip():
    from homepbx.providers import load_templates

    return copy.deepcopy(load_templates(PROVIDERS)["telekom"]["sip"])


@pytest.fixture
def snap(telekom_sip):
    """Schnappschuss, einer typischen Heimanlage nachempfunden ist (ohne echte Passwoerter)."""
    return {
        "settings": {
            "country_code": "49",
            "local_nets": "192.168.10.0/24,192.168.20.0/24,192.168.30.0/24",
            "external_address": "example.dyndns.test",
            "sip_port": "5060",
            "rtp_start": "30000",
            "rtp_end": "31000",
            "emergency_number_id": "",
        },
        "trunks": [
            {
                "id": 1, "name": "Telekom", "provider_template": "telekom", "enabled": 1,
                "auth_username": "", "password": "geheim-test", "sip": telekom_sip,
                "numbers": [
                    {"id": 1, "trunk_id": 1, "e164": "+49305550101", "label": "Haupt", "register": 1,
                     "target_type": "ring_group", "target_id": 1, "enabled": 1},
                    {"id": 2, "trunk_id": 1, "e164": "+49305550102", "label": "Anna", "register": 1,
                     "target_type": "external", "target_id": 1, "enabled": 1},
                    {"id": 3, "trunk_id": 1, "e164": "+49305550103", "label": "Büro", "register": 1,
                     "target_type": "extension", "target_id": 2, "enabled": 1},
                    {"id": 4, "trunk_id": 1, "e164": "+49305550104", "label": "aus", "register": 1,
                     "target_type": "hangup", "target_id": None, "enabled": 0},
                ],
            }
        ],
        "extensions": [
            {"id": 1, "internal_number": "100", "name": "Macbook", "sip_username": "100", "password": "pw100",
             "outbound_number_id": 1, "allow_international": 0, "allow_premium": 0, "max_contacts": 1,
             "ring_seconds": 30, "enabled": 1, "device_kind": "zoiper"},
            {"id": 2, "internal_number": "102", "name": "Büro", "sip_username": "102", "password": "pw102",
             "outbound_number_id": 3, "allow_international": 1, "allow_premium": 0, "max_contacts": 1,
             "ring_seconds": 25, "enabled": 1, "device_kind": "yealink"},
            {"id": 3, "internal_number": "103", "name": "Ohne Nummer", "sip_username": "103", "password": "pw103",
             "outbound_number_id": None, "allow_international": 0, "allow_premium": 0, "max_contacts": 2,
             "ring_seconds": 30, "enabled": 1, "device_kind": "other"},
        ],
        "ring_groups": [
            {"id": 1, "name": "Alle", "internal_number": "600", "strategy": "all", "ring_seconds": 20,
             "fallback_type": "extension", "fallback_id": 2, "members": [1, 2]},
        ],
        "external_targets": [
            {"id": 1, "name": "Handy Anna", "number": "+49 170 0000000", "via_number_id": 2},
        ],
        "caller_rules": [
            {"id": 1, "match": "anonymous", "number_id": None, "target_type": "hangup", "target_id": None,
             "position": 0},
        ],
    }
