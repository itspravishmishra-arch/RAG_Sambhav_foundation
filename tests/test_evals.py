from conftest import Script
from pipeline.evals import load_dataset, result_set, run_eval


def test_sample_dataset_scores_100_percent_with_a_perfect_model(make_pipeline):
    items = load_dataset("evals/sample_eval.jsonl")
    assert len(items) == 6
    perfect = Script(sql=[i["gold_sql"] for i in items], answer="Here you go.")
    pipe = make_pipeline(perfect)
    report = run_eval(pipe, items, concurrency=1)
    s = report["summary"]
    assert s["execution_accuracy"] == 1.0 and s["answer_accuracy"] == 1.0 and s["sql_valid_rate"] == 1.0
    assert s["failures"] == [] and pipe.metrics.last_eval["n"] == 6


def test_wrong_sql_is_caught_and_reported(make_pipeline):
    items = [{"question": "How many customers do we have?", "gold_sql": "SELECT COUNT(*) FROM customers", "expect": ["60"]},
             {"question": "How many orders were cancelled?", "gold_sql": "SELECT COUNT(*) FROM orders WHERE status = 'cancelled'",
              "expect": ["45"]}]
    model = Script(sql=[items[0]["gold_sql"], "SELECT COUNT(*) FROM orders"])
    s = run_eval(make_pipeline(model), items, concurrency=1)["summary"]
    assert s["execution_accuracy"] == .5 and s["answer_accuracy"] == .5 and len(s["failures"]) == 1
    assert "cancelled" in s["failures"][0]["question"]


def test_result_sets_ignore_order_and_float_noise():
    assert result_set([(1, 2.00001), (3, "x ")]) == result_set([(3, "x"), (1, 2.00001)])
    assert result_set([(1,)]) != result_set([(2,)])


def test_a_broken_gold_query_is_reported_not_raised(make_pipeline):
    items = [{"question": "How many customers do we have?", "gold_sql": "SELECT nope FROM nowhere"}]
    r = run_eval(make_pipeline(Script()), items, concurrency=1)
    assert r["items"][0]["exec_match"] is False and "gold SQL failed" in r["items"][0]["error"]
