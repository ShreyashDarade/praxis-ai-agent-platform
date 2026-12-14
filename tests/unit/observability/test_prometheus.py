"""Prometheus exposition rendering - pure, no app, DB or network."""
from praxis.observability import prometheus
from praxis.observability.metrics import MetricsRegistry


def test_counter_with_labels_roundtrips_into_exposition_format():
    reg = MetricsRegistry()
    reg.increment("praxis.llm.calls", labels={"purpose": "planning", "model": "claude-x"})
    reg.increment("praxis.llm.calls", 2, labels={"purpose": "planning", "model": "claude-x"})

    text = prometheus.render(reg.snapshot())

    assert "# TYPE praxis_llm_calls counter" in text
    assert 'praxis_llm_calls{model="claude-x",purpose="planning"} 3.0' in text


def test_histogram_is_exposed_as_summary_with_sum_and_count():
    reg = MetricsRegistry()
    for value in (0.1, 0.2, 0.3):
        reg.observe("praxis.task.latency_seconds", value)

    text = prometheus.render(reg.snapshot())

    assert "# TYPE praxis_task_latency_seconds summary" in text
    assert 'praxis_task_latency_seconds{quantile="0.95"}' in text
    assert "praxis_task_latency_seconds_count 3" in text
    assert "praxis_task_latency_seconds_sum 0.6" in text


def test_type_line_emitted_once_per_metric_family():
    reg = MetricsRegistry()
    reg.increment("praxis.cache.hits", labels={"scope": "a"})
    reg.increment("praxis.cache.hits", labels={"scope": "b"})

    text = prometheus.render(reg.snapshot())

    assert text.count("# TYPE praxis_cache_hits counter") == 1


def test_label_values_are_escaped():
    snapshot = {"counters": {'x{path=a"b}': 1.0}, "histograms": {}}

    assert 'x{path="a\\"b"} 1.0' in prometheus.render(snapshot)


def test_empty_registry_renders_valid_empty_body():
    assert prometheus.render({"counters": {}, "histograms": {}}) == "\n"
