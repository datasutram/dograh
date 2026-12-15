"""Sarvam STT that also reports how much of the streamed audio was speech.

Sarvam's streaming STT receives the whole call audio, silence included, so the
``audio_ms`` Langfuse usage counts every second sent. This service additionally
counts only the audio sent while speech is active and stamps it on the STT span
as ``speech_ms`` metadata, so it can be compared with the provider's billed
seconds. ``audio_ms`` is unchanged.

Speech is active between VAD start and stop, from either Pipecat's local VAD
frames or, when ``vad_signals`` is enabled, Sarvam's own ``START_SPEECH`` and
``END_SPEECH`` events.
"""

from pipecat.frames.frames import (
    Frame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.sarvam.stt import SarvamSTTService

SPEECH_MS_ATTRIBUTE = "langfuse.observation.metadata.speech_ms"


class SpeechMeteredSarvamSTTService(SarvamSTTService):
    """``SarvamSTTService`` that tracks the audio seconds sent during speech."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._speech_active = False
        self._speech_pending_seconds = 0.0
        self._speech_span = None
        self._speech_span_seconds = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self._speech_active = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._speech_active = False
        await super().process_frame(frame, direction)

    async def _handle_message(self, message):
        if getattr(message, "type", None) == "events":
            signal = getattr(message.data, "signal_type", None)
            if signal == "START_SPEECH":
                self._speech_active = True
            elif signal == "END_SPEECH":
                self._speech_active = False
        await super()._handle_message(message)

    def _record_stt_audio_usage(self, audio: bytes | bytearray):
        super()._record_stt_audio_usage(audio)
        if self._speech_active and self.sample_rate > 0:
            self._speech_pending_seconds += len(audio) / (self.sample_rate * 2)

    async def emit_stt_usage_metrics(self):
        self._attach_speech_to_span()
        await super().emit_stt_usage_metrics()

    def _attach_speech_to_span(self):
        """Add the pending speech seconds to the open STT span, if there is one.

        Without an open span the seconds stay pending and land on the next one.
        """
        if self._speech_pending_seconds <= 0:
            return
        state = getattr(self, "_stt_span_state", None)
        span = state.get("span") if state else None
        if span is None:
            return
        if span is not self._speech_span:
            self._speech_span = span
            self._speech_span_seconds = 0.0
        self._speech_span_seconds += self._speech_pending_seconds
        self._speech_pending_seconds = 0.0
        span.set_attribute(SPEECH_MS_ATTRIBUTE, round(self._speech_span_seconds * 1000))
