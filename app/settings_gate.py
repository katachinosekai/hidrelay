"""Shared gating for wheelbase settings writes on physically untested models.

Every write path asks this module which fields are visible and writable. The
untested-model policy is a single configuration value:

- ``feel_two_step``: option (a), chosen by the user and active. Feel settings
  unlock after a per-serial "not physically tested" acknowledgement. Every
  change to a critical field (steering angle, lock, lock strength, reversed or
  negative force-feedback strength, torque, RF channel) needs a second
  confirmation at the time of that change.
- ``all_one_warning``: option (b). All known settings unlock after one acknowledgement.
- ``feel_only``: option (c). Only feel settings unlock; critical ones never do.
- ``disabled``: untested models are read-only.

The verified Alpha Ultimate keeps its tested flow. EVO-series bases and
unrecognized devices stay read-only under every policy, and only fields with a
known encoding for the family are ever shown.
"""

from dataclasses import dataclass, field
import os

from device_consent import has_consent, set_consent
from device_registry import BASES_BY_KEY, CRITICAL_FIELDS, UNTESTED_SAFE_FIELDS


POLICY_DISABLED = "disabled"
POLICY_FEEL_TWO_STEP = "feel_two_step"
POLICY_ALL_ONE_WARNING = "all_one_warning"
POLICY_FEEL_ONLY = "feel_only"
POLICIES = (POLICY_DISABLED, POLICY_FEEL_TWO_STEP, POLICY_ALL_ONE_WARNING, POLICY_FEEL_ONLY)

# The single switch for untested-model writes. The user chose option (a).
UNTESTED_WRITE_POLICY = POLICY_FEEL_TWO_STEP

# Saved once per wheelbase serial.
ACK_UNTESTED = "untested-settings"
# Asked again for every change that touches a critical field; never saved.
CONFIRM_CRITICAL = "critical-change"

WARNINGS = {
    ACK_UNTESTED: ("HIDRelay has not been physically tested with the {model}. Its settings use the same "
                   "report layout as the tested Alpha Ultimate, and every write is backed up, range-checked "
                   "and read back, with automatic restore when the wheelbase does not confirm it. "
                   "Allow feel settings writes on this wheelbase (serial ending {serial})? Steering angle, "
                   "lock, reversed force feedback and torque will still ask each time."),
}
CRITICAL_WARNING = ("This change affects {fields} on the untested {model}. These settings can reverse force "
                    "feedback, change steering travel and lock, or raise torque. Keep hands clear of the "
                    "wheel. Apply this change?")


class CriticalConfirmationRequired(ValueError):
    """A change touches a critical field and was not confirmed for this apply."""


def active_policy() -> str:
    """The configured policy. HIDRELAY_UNTESTED_SETTINGS may only tighten it to disabled."""
    if os.environ.get("HIDRELAY_UNTESTED_SETTINGS") == POLICY_DISABLED:
        return POLICY_DISABLED
    if UNTESTED_WRITE_POLICY not in POLICIES:
        return POLICY_DISABLED
    return UNTESTED_WRITE_POLICY


@dataclass(frozen=True)
class SettingsAccess:
    family: str | None
    tested: bool
    visible: frozenset = field(default_factory=frozenset)
    writable: frozenset = field(default_factory=frozenset)
    # Acknowledgement kind -> fields it would unlock now.
    pending: tuple[tuple[str, frozenset], ...] = ()
    reason: str = ""
    # Writable fields whose changes need a confirmation on every apply.
    confirm_each: frozenset = field(default_factory=frozenset)

    @property
    def next_ack(self) -> str | None:
        return self.pending[0][0] if self.pending else None


def _identity(family: str, serial: str | None) -> dict:
    return {"family": family, "serial": serial}


def settings_access(family: str | None, serial: str | None, *, verified: bool = False,
                    policy: str | None = None) -> SettingsAccess:
    """Visible and writable fields. ``verified`` means the exact tested descriptor."""
    base = BASES_BY_KEY.get(family) if family else None
    if base is None:
        return SettingsAccess(None, False, reason="HIDRelay does not recognize this device. Settings are hidden.")
    if base.protocol != "alpha":
        return SettingsAccess(family, False, reason=f"{base.name} settings are read-only in HIDRelay.")
    if base.settings_tested and verified:
        known = frozenset(base.settings_fields)
        return SettingsAccess(family, True, known, known, reason="Physically tested model.")
    known = frozenset(base.settings_fields) & UNTESTED_SAFE_FIELDS

    policy = active_policy() if policy is None else policy
    feel = known - CRITICAL_FIELDS
    critical = known & CRITICAL_FIELDS
    untested = f"This {base.name} is not physically tested with HIDRelay."
    if policy == POLICY_DISABLED:
        return SettingsAccess(family, False, known, reason=f"{untested} Settings writes are disabled.")
    if not serial:
        return SettingsAccess(family, False, known,
                              reason=f"{untested} Writes need a USB serial number to bind the warning to.")
    if not has_consent(ACK_UNTESTED, _identity(family, serial)):
        unlocks = feel if policy == POLICY_FEEL_ONLY else known
        return SettingsAccess(family, False, known, frozenset(), ((ACK_UNTESTED, unlocks),), untested)
    if policy == POLICY_FEEL_TWO_STEP:
        return SettingsAccess(family, False, known, known, (), untested, confirm_each=critical)
    if policy == POLICY_ALL_ONE_WARNING:
        return SettingsAccess(family, False, known, known, (), untested)
    return SettingsAccess(family, False, known, feel, (), untested)  # POLICY_FEEL_ONLY


def critical_changes(access: SettingsAccess | None, changes: dict, current: dict) -> list[str]:
    """Fields in ``changes`` that need the per-change confirmation, in field order."""
    if access is None:
        return []
    needed = []
    for name in changes:
        if name not in access.confirm_each or current.get(name) == changes[name]:
            continue
        # Force-feedback strength is critical only when it reverses or stays reversed.
        if name == "ff_strength" and changes[name] >= 0 and current.get(name, 0) >= 0:
            continue
        needed.append(name)
    return needed


def require_critical_confirmation(access, changes: dict, current: dict, confirmed: bool) -> None:
    needed = critical_changes(access, changes, current)
    if needed and not confirmed:
        raise CriticalConfirmationRequired(
            "These changes need a second confirmation on this untested wheelbase: " + ", ".join(needed))


def acknowledge(family: str, serial: str | None, kind: str = ACK_UNTESTED, enabled: bool = True) -> None:
    """Record or withdraw the per-serial "not physically tested" acknowledgement."""
    if kind not in WARNINGS:
        raise ValueError("Unknown settings warning. Critical changes are confirmed each time")
    if enabled and active_policy() == POLICY_DISABLED:
        raise ValueError("Settings writes on untested wheelbases are disabled")
    base = BASES_BY_KEY.get(family)
    if base is None or base.protocol != "alpha":
        raise ValueError("This wheelbase has no untested-settings warning")
    set_consent(kind, _identity(family, serial), enabled)


def warning_text(kind: str, model: str, serial: str | None) -> str:
    return WARNINGS[kind].format(model=model, serial=(serial or "")[-4:] or "unknown")


def critical_text(model: str, labels: list[str]) -> str:
    return CRITICAL_WARNING.format(model=model, fields=", ".join(labels))


def clamp_changes(changes: dict, ranges: dict) -> tuple[dict, dict]:
    """Clamp integer requests into each field's range; return (clamped, adjusted originals)."""
    clamped, adjusted = {}, {}
    for name, value in changes.items():
        if name not in ranges:
            raise ValueError(f"Unsupported wheelbase setting: {name}")
        if type(value) is not int:
            raise ValueError(f"{ranges[name][0]} must be an integer")
        _, lower, upper, _ = ranges[name]
        clamped[name] = min(max(value, lower), upper)
        if clamped[name] != value:
            adjusted[name] = value
    return clamped, adjusted


def check_writable(access: SettingsAccess, changes: dict) -> None:
    blocked = sorted(set(changes) - access.writable)
    if blocked:
        detail = access.reason or "These settings are not writable on this wheelbase."
        raise ValueError(f"{detail} Blocked settings: {', '.join(blocked)}")


# ---- rim lighting on physically untested rims ---------------------------------

# Saved once per wheelbase serial plus rim; asked before the first lighting write.
ACK_UNTESTED_LIGHTING = "untested-lighting"
LIGHTING_WARNING = ("HIDRelay has not been physically tested with the {rim} rim's lighting. Its lighting uses "
                    "the same profile layout as the tested GTS, and every write is structure-checked, backed up "
                    "and read back, with automatic restore when the wheel does not confirm it. Allow lighting "
                    "writes for the {rim} on this wheelbase (serial ending {serial})?")


class UntestedLightingError(ValueError):
    """A lighting write on an untested rim was refused (no acknowledgement, or writes disabled)."""


def _lighting_identity(rim_key: str, serial: str | None) -> dict:
    return {"rim": rim_key, "serial": serial}


def lighting_acknowledged(rim_key: str, serial: str | None) -> bool:
    return bool(serial) and has_consent(ACK_UNTESTED_LIGHTING, _lighting_identity(rim_key, serial))


def lighting_write_block(rim_key: str, serial: str | None, *, tested: bool) -> str | None:
    """Why a lighting write is refused on this rim, or None when it may go ahead."""
    if tested:
        return None
    if active_policy() == POLICY_DISABLED:
        return "Lighting writes on physically untested rims are disabled."
    if not serial:
        return "Lighting writes on untested rims need a wheelbase USB serial number to bind the warning to."
    if not lighting_acknowledged(rim_key, serial):
        return "Acknowledge the \"not physically tested\" warning for this rim before changing its lighting."
    return None


def require_lighting_ack(rim_key: str, serial: str | None, *, tested: bool) -> None:
    reason = lighting_write_block(rim_key, serial, tested=tested)
    if reason:
        raise UntestedLightingError(reason)


def acknowledge_lighting(rim_key: str, serial: str | None, enabled: bool = True) -> None:
    """Record or withdraw the per-serial, per-rim "not physically tested" lighting acknowledgement."""
    if enabled and active_policy() == POLICY_DISABLED:
        raise UntestedLightingError("Lighting writes on physically untested rims are disabled")
    set_consent(ACK_UNTESTED_LIGHTING, _lighting_identity(rim_key, serial), enabled)


def lighting_warning_text(rim_name: str, serial: str | None) -> str:
    return LIGHTING_WARNING.format(rim=rim_name, serial=(serial or "")[-4:] or "unknown")
