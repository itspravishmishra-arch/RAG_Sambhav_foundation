from pipeline import bench


def test_each_optimisation_removes_work():
    rows = bench.main(["--requests", "16", "--fast-ms", "20", "--strong-ms", "60", "--embed-ms", "10"])
    base, exact, routed, cache_split, cache_shared = rows
    assert exact["llm_calls_per_req"] < base["llm_calls_per_req"]
    assert routed["mean_ms"] < exact["mean_ms"]
    assert cache_shared["llm_calls_per_req"] < routed["llm_calls_per_req"] and cache_shared["mean_ms"] < routed["mean_ms"]
    assert cache_shared["embed_calls_per_req"] <= cache_split["embed_calls_per_req"]      # one shared call per question
    assert cache_shared["mean_ms"] < base["mean_ms"] / 2
