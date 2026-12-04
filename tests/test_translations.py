"""Every message the setup flows can show exists, and says something true.

A missing translation is silent: Home Assistant shows the raw key (`not_env_config`) in the
dialog. A wrong one is worse. Both kinds shipped: two abort reasons had no message, and the
waste-valve tooltip promised the valve is "forced closed during a shot" when nothing at runtime
has ever operated it.

hassfest only runs in CI (it is a container action), so the rules a new field or message is most
likely to trip are checked here with hassfest's OWN patterns, where a failure takes seconds.
"""

import json
import re
import string
from pathlib import Path

from .test_setup_flows import flow_module  # noqa: F401  (pytest fixture)

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "crop_steering"


def _strings():
    strings = json.loads((INTEGRATION / "strings.json").read_text(encoding="utf-8"))
    english = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )
    assert (
        strings == english
    ), "strings.json and translations/en.json have drifted apart"
    return strings


def _flow_halves():
    source = (INTEGRATION / "config_flow.py").read_text(encoding="utf-8")
    config_part, options_part = source.split("class OptionsFlowHandler")
    return {"config": config_part, "options": options_part}


def test_every_abort_reason_has_a_message_in_the_flow_that_raises_it():
    strings = _strings()
    for section, source in _flow_halves().items():
        reasons = set(re.findall(r'reason="([a-z_]+)"', source))
        assert reasons, f"the scan of the {section} flow found nothing: fix the test"
        missing = reasons - set(strings[section]["abort"])
        assert not missing, f"{section}.abort has no message for {sorted(missing)}"


def test_every_error_key_has_a_message_in_the_flow_that_raises_it():
    strings = _strings()
    for section, source in _flow_halves().items():
        keys = set(re.findall(r'"base": "([a-z_]+)"', source))
        keys |= set(re.findall(r'errors\[[^\]]+\] = "([a-z_]+)"', source))
        missing = keys - set(strings[section].get("error", {}))
        assert not missing, f"{section}.error has no message for {sorted(missing)}"


def test_every_configure_menu_entry_has_a_label():
    menu = re.search(r"menu_options=\[(.*?)\]", _flow_halves()["options"], re.S).group(
        1
    )
    entries = set(re.findall(r'"([a-z_]+)"', menu))
    assert len(entries) >= 2  # the scan still works
    assert entries == set(_strings()["options"]["step"]["init"]["menu_options"])


def test_every_field_on_the_mapping_forms_has_a_label_and_a_tooltip(flow_module):
    strings = _strings()
    fm = flow_module
    forms = {
        ("config", "zones"): fm._zone_schema(24),
        ("config", "hardware"): fm._hardware_schema(),
        ("options", "edit_zones_map"): {
            **fm._zone_schema(24),
            **fm._hardware_schema(),
        },
    }
    for (section, step), schema in forms.items():
        text = strings[section]["step"][step]
        fields = {
            getattr(marker, "schema", getattr(marker, "key", marker))
            for marker in schema
        }
        unlabelled = fields - set(text["data"])
        assert not unlabelled, f"{section}.{step}: no label for {sorted(unlabelled)}"
        untold = fields - set(text["data_description"])
        assert not untold, f"{section}.{step}: no tooltip for {sorted(untold)}"


def test_translations_follow_the_hassfest_rules_that_are_easy_to_break():
    """Patterns copied from home-assistant/core script/hassfest/translations.py.

    1. every translation key is a lowercase slug (a dropdown's option VALUES are translation
       keys too, so an option stored as "L/hr" fails the whole repository's validation);
    2. no placeholder inside single quotes: Home Assistant formats messages with ICU
       MessageFormat, where single quotes ESCAPE braces, so '{unit}' shows the literal {unit};
    3. a tooltip (data_description) may only exist for a field that has a label (data);
    4. every {placeholder} is an identifier (`{from, to}` is not), and nothing looks like an
       HTML tag (`<entry id>` does).
    """
    translation_key = re.compile(r"^(?!.+[_-]{2})(?![_-])[a-z0-9-_]+(?<![_-])$")
    placeholder_in_single_quotes = re.compile(r"'{\w+}'")
    identifier = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
    html = re.compile(r"<[a-z].*?>", re.IGNORECASE)
    strings = _strings()
    bad_keys, bad_quotes, bad_placeholders, bad_html = [], [], [], []

    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                if not translation_key.match(key):
                    bad_keys.append(f"{path}.{key}")
                walk(value, f"{path}.{key}")
        elif isinstance(node, str):
            if placeholder_in_single_quotes.search(node):
                bad_quotes.append(path)
            names = [
                f for _, f, _, _ in string.Formatter().parse(node) if f is not None
            ]
            if not all(identifier.fullmatch(name) for name in names):
                bad_placeholders.append(path)
            if html.search(node):
                bad_html.append(path)

    walk(strings, "strings")
    assert bad_keys == []
    assert bad_quotes == []
    assert bad_placeholders == []
    assert bad_html == []
    for flow in ("config", "options"):
        for step, body in strings[flow]["step"].items():
            orphans = set(body.get("data_description", {})) - set(body.get("data", {}))
            assert (
                not orphans
            ), f"{flow}.{step}: tooltip without a label {sorted(orphans)}"


# ------------------------------------------------------------------ tooltips that must be TRUE
RUNTIME = [
    *INTEGRATION.glob("*.py"),
    *(ROOT / "addons" / "f2_control" / "f2_control").glob("*.py"),
    *(ROOT / "crop-steering-engine" / "src").rglob("*.py"),
]
# Modules that collect, validate or parse the answer. Using it at runtime is something else.
SETUP_ONLY = {"config_flow.py", "setup_api.py"}


def _runtime_consumers(key):
    # The whole key: tank_temperature_sensor is another setting than temperature_sensor.
    word = re.compile(rf"(?<!\w){re.escape(key)}(?!\w)")
    return sorted(
        path.name
        for path in RUNTIME
        if path.name not in SETUP_ONLY and word.search(path.read_text(encoding="utf-8"))
    )


def test_a_field_nothing_reads_does_not_promise_that_something_will():
    """If one of these gains a runtime consumer, this test fails - and that is the prompt to put
    the behaviour back into its tooltip. Until then the tooltip must not invent one: a grower
    who reads 'forced closed during a shot' will plumb a recirculating system around it.
    """
    promised = {
        "notification_service": ("where alerts go",),
    }
    strings = _strings()
    for key, claims in promised.items():
        assert _runtime_consumers(key) == [], (
            f"{key} is now read at runtime: say what it does in its tooltip, "
            "then move it out of this test"
        )
        for flow, step in (("config", "hardware"), ("options", "edit_zones_map")):
            tooltip = strings[flow]["step"][step]["data_description"][key].lower()
            for claim in claims:
                assert (
                    claim not in tooltip
                ), f"{flow}.{step}.{key} still claims '{claim}'"
    # The room climate sensors are read now (the engine descriptor, for the dashboard's history
    # chart, and the controller's opt-in water-and-VPD record) and never water: their tooltips say so.
    for key in ("temperature_sensor", "humidity_sensor", "vpd_sensor"):
        assert _runtime_consumers(key) == [
            "controller.py",
            "controller_state.py",
            "room.py",
        ], key
        for flow, step in (("config", "hardware"), ("options", "edit_zones_map")):
            tooltip = strings[flow]["step"][step]["data_description"][key]
            assert "history chart" in tooltip and "never waters from" in tooltip
            assert "Water vs VPD" in tooltip
            assert "analytics" not in tooltip.lower()
    # The waste valve is read now (the engine descriptor), and only under the room's waste valve rule, which is
    # Off until chosen: its tooltip says so, and never that it is closed whatever the rule.
    assert _runtime_consumers("waste_switch") == ["room.py", "safety_ops.py"]
    for flow, step in (("config", "hardware"), ("options", "edit_zones_map")):
        waste = strings[flow]["step"][step]["data_description"]["waste_switch"]
        assert "By default the controller does not operate this valve" in waste
        assert "Close for each shot" in waste and "never opens it" in waste
        assert "forced closed" not in waste.lower()
    # The grow light is read now (the engine descriptor; the controller checks it against the hours): its tooltip
    # says that, and that day and night still come from the hours.
    for flow, step in (("config", "hardware"), ("options", "edit_zones_map")):
        light = strings[flow]["step"][step]["data_description"]["light_entity"]
        assert (
            "come from the lights-on and lights-off hours" in light
            and "checks it" in light
        )


def test_the_plumbing_question_says_what_it_commits_you_to_and_the_pump_tooltip_defers_to_it():
    """Whether a room has a pump is no longer read off an empty field: it is asked. The person
    answering has to be told, where they answer, that the switches must then match and that a
    mismatch stops watering rather than running the valve with no pump."""
    strings = _strings()
    for flow, step in (("config", "hardware"), ("options", "edit_zones_map")):
        text = strings[flow]["step"][step]
        assert (
            list(text["data"])[0] == "plumbing"
        )  # asked before the switches it governs
        question = text["data_description"]["plumbing"]
        assert "refuses to save" in question and "refuses to water" in question
        for key in ("pump_switch", "main_line_switch"):
            tooltip = text["data_description"][key]
            assert "plumbing above" in tooltip and "EMPTY when it does not" in tooltip
        # 2.18.1 told the truth about inference; with a declared layout that text would now be false
        assert "NEVER run a pump" not in text["data_description"]["pump_switch"]


def test_every_plumbing_layout_has_a_plain_english_choice_and_nothing_else_does():
    from custom_components.crop_steering.plumbing import LABELS, PLUMBING_LAYOUTS

    options = _strings()["selector"]["plumbing"]["options"]
    assert set(options) == set(PLUMBING_LAYOUTS) == set(LABELS)
    assert list(options) == list(PLUMBING_LAYOUTS)  # offered simplest first


def test_the_probe_tooltips_name_the_method_a_zone_starts_with():
    """A zone's probes become one reading by the zone's "from probes" setting, whose first option
    is the default (const.PROBE_METHODS, select.py). The tooltips said "the average ... does not
    reject an outlier" while every zone starts on the median, and with three or more readings one
    that is far from the others is left out, for moisture and for EC (calculations.fuse_probes,
    const.PROBE_FAR)."""
    const = (INTEGRATION / "const.py").read_text(encoding="utf-8")
    first = re.search(r'^PROBE_METHODS = \["(\w+)"', const, re.M).group(1)
    select = (INTEGRATION / "select.py").read_text(encoding="utf-8")
    assert 'name=f"Zone {zone_num} {label} from probes"' in select
    labels = dict(re.findall(r'\("(vwc|ec)", "(\w+)", "mdi:', select))
    assert set(labels) == {"vwc", "ec"}
    seen = 0
    for half in (_strings()["config"], _strings()["options"]):
        for step in half["step"].values():
            for field, tooltip in (step.get("data_description") or {}).items():
                kind = re.fullmatch(r"zone_\d+_(vwc|ec)", field)
                if not kind:
                    continue
                seen += 1
                assert f"is the {first.lower()} " in tooltip, field
                assert "is the average" not in tooltip, field
                assert "does not reject an outlier" not in tooltip, field
                assert "far from the others is not used" in tooltip, field
                assert f'"{labels[kind[1]]} from probes"' in tooltip, field
    assert seen == 96  # 24 zones, moisture and EC, in the wizard and in Configure
