"""Caller-ID rotation for campaign calls.

Fork-owned package (datasutram). Upstream files only call into it through
hooks marked ``# datasutram: caller-id-rotation``; with the
``CALLER_ID_ROTATION_ENABLED`` flag off every call behaves exactly as upstream.
"""

from api.services.caller_id.selector import caller_id_rotation

__all__ = ["caller_id_rotation"]
