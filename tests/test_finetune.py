"""Fine-tuning dataset export (spec 11 / spec 07): label bands + no seed leakage."""
from finetune import export_dataset as ex


def test_label_bands():
    assert ex.derive_label(None, 0.0, 0.25, 0.55)["state"] == "NORMAL"
    assert ex.derive_label("bearing_wear", 0.1, 0.25, 0.55)["state"] == "NORMAL"   # below watch
    assert ex.derive_label("bearing_wear", 0.4, 0.25, 0.55)["state"] == "WATCH"
    assert ex.derive_label("bearing_wear", 0.9, 0.25, 0.55)["state"] == "ANOMALY"


def test_anomaly_label_escalates_and_names_cause():
    v = ex.derive_label("seal_leak", 0.9, 0.25, 0.55)
    assert v["recommend_escalate"] is True
    assert v["suspected_cause"] == ex.FAULT_CAUSE["seal_leak"]


def test_split_is_a_partition_by_seed():
    seeds = range(20)
    splits = {s: ex._split(s, seeds) for s in seeds}
    assert set(splits.values()) == {"train", "val", "test"}
    # every seed maps to exactly one split (deterministic, no leakage)
    for s in seeds:
        assert ex._split(s, seeds) == splits[s]


def test_no_scenario_seed_leaks_across_splits():
    from edge.run_edge import load_config
    edge_cfg = load_config("config/edge-01.yaml")
    sim_cfg = load_config("config/mill.yaml")
    seeds = range(10)
    by_split = {"train": set(), "val": set(), "test": set()}
    for seed, _ex in ex.generate(edge_cfg, sim_cfg, seeds, [0.5], 1, 0.25, 0.55):
        by_split[ex._split(seed, seeds)].add(seed)
    assert by_split["train"].isdisjoint(by_split["test"])
    assert by_split["train"].isdisjoint(by_split["val"])
    assert by_split["val"].isdisjoint(by_split["test"])
