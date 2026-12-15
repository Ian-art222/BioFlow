from scripts import graph_benchmark as bench


def test_seeded_graph_shapes():
    edges = bench.topology(100, 17)
    assert edges == bench.topology(100, 17) != bench.topology(100, 18)
    assert len(set(edges)) == len(edges) == 300
    assert all(0 <= parent < child < 100 for parent, child in edges)
    assert not any(20 in pair for pair in edges)
    assert {(0, 1), (0, 2), (1, 3), (2, 3)} <= set(edges)
    assert {(0, i) for i in range(1, 20)} <= set(edges)
    assert {(i, i + 1) for i in range(21, 99)} <= set(edges)
    assert [e for e in edges if e[0] < 20] == [e for e in bench.topology(300, 17) if e[0] < 20]


def test_measurements():
    result = bench.measure(100, 2, seed=17)
    assert result["shape"]["runs"] == 100 and result["shape"]["edges"] == 300
    assert result["shape"]["cross_module"] > 0
    assert result["environment"]["sqlite"] and result["environment"]["python"]
    assert {(r["storage"], r["cache"], r["case"]) for r in result["cases"]} == {
        (store, cache, op)
        for store in ("disk", "memory")
        for cache in ("cold", "warm")
        for op in ("status", "local", "impact", "cascade")
    }
    for r in result["cases"]:
        assert r["peak_python_bytes"] > 0 and len(r["ms"]) == 2
        assert r["p95_ms"] == max(r["ms"]) and min(r["ms"]) > 0
        assert r["sql"] > 0 and r["rows"] > 0
        assert (
            r["result_size"] == {"status": 100, "local": 20, "impact": 20, "cascade": 79}[r["case"]]
        )


def test_retained_baseline():
    import json
    from pathlib import Path

    raw = Path(__file__).resolve().parents[2] / "docs/dev/graph_baseline.jsonl"
    measurements = [json.loads(line) for line in raw.read_text().splitlines()]
    assert [r["shape"]["runs"] for r in measurements] == [1000, 10000]
    for data in measurements:
        assert len(data["cases"]) == 16
        for case in data["cases"]:
            assert len(case["ms"]) == 30
            assert case["p95_ms"] == sorted(case["ms"])[28]
