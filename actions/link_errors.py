"""Transport vs app error — har link (ntfy/mqtt/rtc/...) ek bhasha bole.

AppError:       phone bola "kaam fail" (galat command, permission nahi...).
                Retry BEKAAR — seedha user ko dikhao.
TransportError: rasta-fail (timeout, net, relay down...).
                Dusra transport / retry JAIZ hai.
"""


class AppError(RuntimeError):
    """Phone-side fail — retry mat karo."""


class TransportError(RuntimeError):
    """Rasta-fail — retry / fallback karo."""
