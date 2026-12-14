from opentelemetry.sdk.trace import TracerProvider

from api.services.pipecat.tracing_config import (
    _OrgAttributeSpanProcessor,
    set_current_campaign_id,
)


def _span_attrs(campaign_id):
    provider = TracerProvider()
    provider.add_span_processor(_OrgAttributeSpanProcessor())
    set_current_campaign_id(campaign_id)
    try:
        span = provider.get_tracer("t").start_span("llm")
        return dict(span.attributes)
    finally:
        set_current_campaign_id(None)


def test_every_span_in_a_campaign_carries_the_session_id():
    attrs = _span_attrs(42)
    assert attrs["langfuse.session.id"] == "campaign-42"
    assert attrs["langfuse.observation.metadata.campaign_id"] == "42"


def test_span_outside_a_campaign_has_no_session_id():
    assert "langfuse.session.id" not in _span_attrs(None)
