"""Speech-only STT seconds reach the STT span as ``speech_ms`` metadata."""

from unittest.mock import MagicMock

import pytest

pytest.importorskip("sarvamai")

from api.services.pipecat.speech_metered_stt import (
    SPEECH_MS_ATTRIBUTE,
    SpeechMeteredSarvamSTTService,
)

RATE = 16000
ONE_SECOND = b"\x00\x00" * RATE


def _service():
    service = SpeechMeteredSarvamSTTService(api_key="test", sample_rate=RATE)
    service._sample_rate = RATE  # set from the StartFrame in a running pipeline
    service._stt_span_state = {"span": MagicMock()}
    return service


def test_only_audio_sent_during_speech_counts_as_speech():
    service = _service()
    service._record_stt_audio_usage(ONE_SECOND)  # silence
    service._speech_active = True
    service._record_stt_audio_usage(ONE_SECOND * 2)
    service._speech_active = False
    service._record_stt_audio_usage(ONE_SECOND)  # silence

    assert service._stt_usage_pending_seconds == pytest.approx(4.0)
    assert service._speech_pending_seconds == pytest.approx(2.0)


@pytest.mark.asyncio
async def test_speech_ms_is_stamped_on_the_open_span_and_accumulates():
    service = _service()
    span = service._stt_span_state["span"]
    service._speech_active = True
    service._record_stt_audio_usage(ONE_SECOND)
    await service.emit_stt_usage_metrics()
    service._record_stt_audio_usage(ONE_SECOND[: len(ONE_SECOND) // 2])
    await service.emit_stt_usage_metrics()

    assert span.set_attribute.call_args_list[-1].args == (SPEECH_MS_ATTRIBUTE, 1500)


@pytest.mark.asyncio
async def test_speech_waits_for_a_span_and_restarts_on_a_new_one():
    service = _service()
    first = service._stt_span_state["span"]
    service._stt_span_state["span"] = None
    service._speech_active = True
    service._record_stt_audio_usage(ONE_SECOND)
    await service.emit_stt_usage_metrics()
    assert first.set_attribute.call_count == 0

    service._stt_span_state["span"] = first
    await service.emit_stt_usage_metrics()
    assert first.set_attribute.call_args.args == (SPEECH_MS_ATTRIBUTE, 1000)

    second = MagicMock()
    service._stt_span_state["span"] = second
    service._record_stt_audio_usage(ONE_SECOND)
    await service.emit_stt_usage_metrics()
    assert second.set_attribute.call_args.args == (SPEECH_MS_ATTRIBUTE, 1000)


@pytest.mark.asyncio
async def test_sarvam_vad_signals_toggle_speech():
    service = _service()
    for signal, expected in (("START_SPEECH", True), ("END_SPEECH", False)):
        message = MagicMock()
        message.type = "events"
        message.data.signal_type = signal
        service.broadcast_frame = MagicMock(side_effect=lambda *a, **k: _noop())
        service._call_event_handler = MagicMock(side_effect=lambda *a, **k: _noop())
        await service._handle_message(message)
        assert service._speech_active is expected


async def _noop():
    return None
