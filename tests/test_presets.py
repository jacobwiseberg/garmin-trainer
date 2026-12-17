"""Coach presets: built-ins, schema validation, user overrides and the active preset."""

from __future__ import annotations

import copy
import json
import shutil

import pytest

from garmin_trainer import presets
from garmin_trainer.presets import PresetError
from garmin_trainer.storage import Store

BUILTIN_IDS = {"physiologist", "drill-sergeant", "minimum-effective-dose", "injury-averse"}


@pytest.fixture(scope="module")
def builtin():
    return presets.load(user_dir=False)


@pytest.fixture
def physio_doc(builtin):
    return copy.deepcopy(builtin.get("physiologist").data)


@pytest.fixture
def store(tmp_path):
    s = Store.open_path(tmp_path / "trainer.db")
    yield s
    s.close()


def write(directory, name, data):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


# -- built-ins --------------------------------------------------------------------------------------

def test_the_four_builtins_load_and_validate(builtin):
    assert set(builtin.presets) == BUILTIN_IDS and builtin.errors == []
    assert presets.DEFAULT_PRESET in builtin.presets
    for preset in builtin.presets.values():
        assert presets.validate(preset.data) == []
        assert set(preset.persona["sample_lines"]) == set(presets.ACTIONS)
        assert preset.source == "builtin" and preset.summary()["name"] == preset.name
    assert [p["name"] for p in builtin.listing()] == sorted(p.name for p in builtin.presets.values())


def test_every_builtin_can_stop_training(builtin):
    """Safety floor: each preset has at least one rule that skips the session."""
    for preset in builtin.presets.values():
        assert any(rule["action"] == "skip" for rule in preset.readiness["rules"]), preset.id


def mildest_hrv_trigger(preset) -> float:
    return max(c["value"] for r in preset.readiness["rules"] for c in r["when"]
               if c["metric"] == "hrv_vs_baseline_pct" and r["action"] != "keep")


def test_presets_differ_in_how_early_they_react(builtin):
    injury, physio, drill = (mildest_hrv_trigger(builtin.get(i))
                             for i in ("injury-averse", "physiologist", "drill-sergeant"))
    assert injury > physio > drill  # -8% reacts before -10%, which reacts before -18%
    assert builtin.get("injury-averse").philosophy["progression"]["weekly_volume_increase_pct_max"] < \
        builtin.get("drill-sergeant").philosophy["progression"]["weekly_volume_increase_pct_max"]
    assert builtin.get("minimum-effective-dose").philosophy["sessions_per_week"]["max"] <= 4


def test_lookup_is_case_insensitive_and_unknown_ids_list_the_options(builtin):
    assert builtin.get(" Drill-Sergeant ").id == "drill-sergeant"
    with pytest.raises(PresetError, match="Available: drill-sergeant, injury-averse"):
        builtin.get("yoda")


def test_a_broken_builtin_is_a_bug_not_a_skip(tmp_path):
    for path in presets.BUILTIN_DIR.glob("*.json"):
        shutil.copy(path, tmp_path / path.name)
    doc = json.loads((tmp_path / "physiologist.json").read_text())
    doc["philosophy"]["intensity_distribution"]["easy_pct"] = 90
    (tmp_path / "physiologist.json").write_text(json.dumps(doc))
    with pytest.raises(PresetError, match="add up to 100"):
        presets.load_builtin(tmp_path)
    (tmp_path / "physiologist.json").rename(tmp_path / "physio.json")
    shutil.copy(presets.BUILTIN_DIR / "physiologist.json", tmp_path / "physio.json")
    with pytest.raises(PresetError, match="must be named physiologist.json"):
        presets.load_builtin(tmp_path)


# -- validation -----------------------------------------------------------------------------------------

def broken(doc, path, value=None, *, delete=False):
    target = doc
    for key in path[:-1]:
        target = target[key]
    if delete:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return doc


@pytest.mark.parametrize("path, value, message", [
    (("id",), "Not A Slug", "preset.id must be a lowercase slug"),
    (("schema",), 2, "preset.schema must be 1"),
    (("name",), "", "preset.name must be a non-empty string"),
    (("surprise",), True, "unknown field(s) surprise"),
    (("persona", "style"), [], "persona.style must be a list"),
    (("persona", "sample_lines", "skip"), None, "persona.sample_lines.skip"),
    (("philosophy", "intensity_distribution", "hard_pct"), 30, "add up to 100"),
    (("philosophy", "sessions_per_week"), {"min": 6, "max": 3}, "min is above max"),
    (("philosophy", "progression", "weekly_volume_increase_pct_max"), 50, "from 0 to 30"),
    (("philosophy", "recovery", "after_hard_day"), "party", "after_hard_day must be"),
    (("readiness_thresholds", "rules"), [], "rules must be a list of 1-30"),
    (("readiness_thresholds", "missing_data"), {"action": "scale", "why": "x"}, "action 'scale' needs adjust"),
])
def test_validation_reports_each_problem(physio_doc, path, value, message):
    problems = presets.validate(broken(physio_doc, path, value))
    assert any(message in p for p in problems), problems


def rule(**overrides):
    base = {"id": "rule-a", "when": [{"metric": "hrv_vs_baseline_pct", "op": "<=", "value": -10}],
            "action": "keep", "why": "because"}
    return {**base, **overrides}


@pytest.mark.parametrize("bad, message", [
    (rule(action="scale"), "action 'scale' needs adjust"),
    (rule(action="scale", adjust={}), "needs duration_pct and/or max_intensity"),
    (rule(action="scale", adjust={"duration_pct": 5}), "duration_pct must be an integer from 10 to 100"),
    (rule(action="scale", adjust={"max_intensity": "race"}), "max_intensity must be one of"),
    (rule(action="swap"), "needs swap_to"),
    (rule(action="keep", swap_to="easy"), "only for action 'swap'"),
    (rule(action="skip", adjust={"duration_pct": 50}), "adjust is only for action 'scale'"),
    (rule(action="nap"), "action must be one of keep, scale, swap, skip"),
    (rule(when=[{"metric": "vibes", "op": "<", "value": 1}]), "metric must be one of"),
    (rule(when=[{"metric": "hrv_status", "op": "<", "value": ["LOW"]}]), "only supports op 'in'"),
    (rule(when=[{"metric": "hrv_status", "op": "in", "value": ["MEH"]}]), "must list HRV statuses"),
    (rule(when=[{"metric": "body_battery_wake", "op": "<", "value": 140}]), "from 0 to 100"),
    (rule(when=[{"metric": "sleep_hours", "op": "=", "value": 6}]), "op must be one of"),
    (rule(when=[{"metric": "sleep_hours", "op": "<", "value": 6, "for_days": 9}]), "for_days"),
    (rule(when=[]), "when must list 1-4 conditions"),
    (rule(why=""), "why must be a non-empty string"),
])
def test_rule_validation(physio_doc, bad, message):
    physio_doc["readiness_thresholds"]["rules"] = [bad]
    problems = presets.validate(physio_doc)
    assert any(message in p for p in problems), problems


def test_rule_ids_must_be_unique_slugs(physio_doc):
    physio_doc["readiness_thresholds"]["rules"] = [rule(), rule()]
    assert [p for p in presets.validate(physio_doc)] == [
        "readiness_thresholds.rules[1].id 'rule-a' is used twice"]
    physio_doc["readiness_thresholds"]["rules"] = [rule(id="R"), rule(id="R")]
    problems = presets.validate(physio_doc)
    assert any("must be a short lowercase slug" in p for p in problems)
    assert any("used twice" in p for p in problems)


def test_a_valid_rule_passes(physio_doc):
    physio_doc["readiness_thresholds"]["rules"] = [rule()]
    assert presets.validate(physio_doc) == []


def test_non_objects_are_rejected():
    assert presets.validate([]) == ["preset must be an object"]
    assert presets.validate(None) == ["preset must be an object"]


# -- user presets -----------------------------------------------------------------------------------------

def test_user_presets_extend_and_override(tmp_path, physio_doc):
    user = tmp_path / "presets"
    write(user, "marathon.json", {
        "extends": "physiologist", "id": "marathon-block", "name": "Marathon Block",
        "tagline": "Physiologist rules with a bigger long run.",
        "philosophy": {"long_session_max_pct_of_week": 35, "sessions_per_week": {"max": 7}}})
    write(user, "drill.json", {"extends": "drill-sergeant", "id": "drill-sergeant",
                               "persona": {"tone": "Gruff but quieter."}})
    write(user, "notes.txt", "ignored, not JSON")
    catalog = presets.load(user)
    assert catalog.errors == []
    marathon = catalog.get("marathon-block")
    assert marathon.source == "marathon.json"
    assert marathon.philosophy["long_session_max_pct_of_week"] == 35
    assert marathon.philosophy["sessions_per_week"] == {"min": 4, "max": 7}  # merged key by key
    assert marathon.readiness == physio_doc["readiness_thresholds"]  # inherited untouched
    drill = catalog.get("drill-sergeant")
    assert drill.source == "drill.json" and drill.persona["tone"] == "Gruff but quieter."
    assert drill.persona["sample_lines"]["skip"].startswith("HRV in the basement")
    assert presets.load(user_dir=False).get("drill-sergeant").source == "builtin"  # built-ins are not modified


def test_invalid_user_presets_are_skipped_with_reasons(tmp_path):
    user = tmp_path / "presets"
    write(user, "a-broken.json", "{not json")
    write(user, "b-unknown-base.json", {"extends": "zen-master", "id": "zen"})
    write(user, "c-invalid.json", {"extends": "physiologist", "id": "fast",
                                   "philosophy": {"intensity_distribution": {"hard_pct": 50}}})
    write(user, "d-first.json", {"extends": "physiologist", "id": "mine", "name": "Mine"})
    write(user, "e-second.json", {"extends": "injury-averse", "id": "mine", "name": "Mine too"})
    write(user, "f-huge.json", " " * (presets.MAX_FILE_BYTES + 1))
    catalog = presets.load(user)
    assert set(catalog.presets) == BUILTIN_IDS | {"mine"}
    assert catalog.get("mine").name == "Mine"
    text = "\n".join(catalog.errors)
    assert len(catalog.errors) == 5
    for expected in ("a-broken.json is not valid JSON", "unknown built-in 'zen-master'",
                     "c-invalid.json is invalid", "reuses id 'mine'", "larger than 64 KB"):
        assert expected in text


def test_profile_folder_is_used_by_default(tmp_path, monkeypatch):
    user = tmp_path / "plugin-data" / "garmin-trainer" / "presets"
    write(user, "x.json", {"extends": "physiologist", "id": "from-profile", "name": "From profile"})
    monkeypatch.setattr(presets, "user_presets_dir", lambda: user)
    assert "from-profile" in presets.load().presets
    monkeypatch.setattr(presets, "user_presets_dir", lambda: None)  # outside Hermes: built-ins only
    assert set(presets.load().presets) == BUILTIN_IDS


def test_merge_semantics():
    base = {"a": {"b": 1, "c": [1, 2]}, "d": 1}
    out = presets.merge(base, {"a": {"c": [3]}, "e": {"f": 1}})
    assert out == {"a": {"b": 1, "c": [3]}, "d": 1, "e": {"f": 1}}
    assert base == {"a": {"b": 1, "c": [1, 2]}, "d": 1}


# -- the active preset ------------------------------------------------------------------------------------

def test_default_until_one_is_chosen(store, builtin):
    preset, note = presets.active(store, builtin)
    assert preset.id == presets.DEFAULT_PRESET and note is None


def test_switching_persists_across_reopen(tmp_path, builtin):
    path = tmp_path / "trainer.db"
    first = Store.open_path(path)
    assert presets.set_active(first, builtin, "Minimum-Effective-Dose").id == "minimum-effective-dose"
    assert presets.active(first, builtin)[0].id == "minimum-effective-dose"
    presets.set_active(first, builtin, "injury-averse")
    first.close()
    again = Store.open_path(path)
    assert presets.active(again, builtin) == (builtin.get("injury-averse"), None)
    again.close()


def test_unknown_preset_leaves_the_active_one_alone(store, builtin):
    presets.set_active(store, builtin, "drill-sergeant")
    with pytest.raises(PresetError, match="Unknown preset 'coach-carter'"):
        presets.set_active(store, builtin, "coach-carter")
    assert presets.active(store, builtin)[0].id == "drill-sergeant"


def test_a_deleted_user_preset_falls_back_to_the_default(tmp_path, store):
    user = tmp_path / "presets"
    path = write(user, "mine.json", {"extends": "injury-averse", "id": "mine", "name": "Mine"})
    presets.set_active(store, presets.load(user), "mine")
    path.unlink()
    preset, note = presets.active(store, presets.load(user))
    assert preset.id == presets.DEFAULT_PRESET
    assert note is not None and "'mine' is no longer available" in note and "The Physiologist" in note
