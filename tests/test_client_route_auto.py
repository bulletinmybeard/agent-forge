"""af's "/route auto" lifts the cli mode pin for one prompt; without it the pin holds."""

from web.server.mode_routing import client_wants_classification, pinned_client_mode


def test_route_auto_is_read_and_popped():
    overrides = {"route": "auto", "workdir": "/x"}
    assert client_wants_classification(overrides) is True
    assert overrides == {"workdir": "/x"}


def test_other_values_and_missing_flag_keep_the_pin():
    for overrides in ({"route": "agent"}, {}, None):
        assert client_wants_classification(overrides) is False
    assert pinned_client_mode("cli", None, None, "list files") == "agent"


def test_a_bad_flag_is_still_removed_from_the_overrides():
    overrides = {"route": "agent"}
    client_wants_classification(overrides)
    assert "route" not in overrides
