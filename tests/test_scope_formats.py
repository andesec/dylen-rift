"""HackerOne and Burp Suite scope-format conversion tests."""

from __future__ import annotations

from app.engagement.scope_formats import (
    detect_format,
    parse_burp,
    parse_hackerone,
    parse_hackerone_csv,
)


def hackerone_json() -> dict:
    """A small HackerOne structured-scope response."""
    return {
        "data": [
            {"attributes": {"asset_identifier": "https://app.example.com", "asset_type": "URL", "max_severity": "high"}},
            {"attributes": {"asset_identifier": "*.example.com", "asset_type": "WILDCARD"}},
            {"attributes": {"asset_identifier": "10.0.0.0/24", "asset_type": "CIDR"}},
            {"attributes": {"asset_identifier": "api.example.com", "asset_type": "URL", "eligible_for_submission": False}},
            {"attributes": {"asset_identifier": "com.example.app", "asset_type": "GOOGLE_PLAY_APP_ID"}},
        ]
    }


def test_hackerone_json_maps_network_assets_and_skips_others():
    loaded = parse_hackerone(hackerone_json())
    assert [(t.kind, t.value) for t in loaded.targets] == [
        ("url", "https://app.example.com"),
        ("wildcard", "*.example.com"),
        ("cidr", "10.0.0.0/24"),
    ]
    assert loaded.targets[0].criticality == "high"
    assert [t.value for t in loaded.excluded] == ["api.example.com"]
    assert loaded.skipped == ["google_play_app_id: com.example.app"]


def test_hackerone_csv_parses_both_prefixes_and_types():
    csv_text = (
        "identifier,asset_type,eligible_for_submission,max_severity\n"
        "*.acme.test,WILDCARD,true,high\n"
        "10.1.0.0/16,CIDR,true,medium\n"
    )
    loaded = parse_hackerone_csv(csv_text)
    assert [(t.kind, t.value) for t in loaded.targets] == [("wildcard", "*.acme.test"), ("cidr", "10.1.0.0/16")]


def test_burp_import_is_conservative():
    data = {
        "target": {
            "scope": {
                "advanced_mode": True,
                "include": [
                    {"enabled": True, "protocol": "any", "host": ".*\\.acme\\.test$", "port": "", "file": ""},
                    {"enabled": True, "protocol": "any", "host": "^10\\.0\\.0\\.0/24$", "port": "", "file": ""},
                    {"enabled": True, "protocol": "any", "host": "^api\\.acme\\.test$", "port": "", "file": "^/admin.*"},
                    {"enabled": True, "protocol": "https", "host": "^acme\\.test$", "port": "8443", "file": ""},
                ],
                "exclude": [],
            }
        }
    }
    loaded = parse_burp(data)
    assert [(t.kind, t.value) for t in loaded.targets] == [
        ("wildcard", "*.acme.test"),
        ("cidr", "10.0.0.0/24"),
        ("url", "https://acme.test:8443"),
    ]
    assert len(loaded.skipped) == 1


def test_detect_format():
    assert detect_format({"target": {"scope": {}}}) == "burp"
    assert detect_format({"data": []}) == "hackerone"
    assert detect_format([{"asset_type": "URL"}]) == "hackerone"
    assert detect_format({"name": "x", "targets": []}) == "native"
