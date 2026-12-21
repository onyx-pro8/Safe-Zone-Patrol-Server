"""Welcome text shown to a member who joins a network."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.models import Owner
from app.models.owner import OwnerRole
from app.services.access_policy import account_root_id

DEFAULT_MEMBER_JOIN_WELCOME = "Welcome! {member_name} has joined the {network_name}."


def render_member_join_welcome(
    new_owner: Owner,
    *,
    network_name: str,
    template: str | None = None,
) -> str:
    """Replace member / network placeholders in the welcome template."""
    raw = (template or "").strip() or DEFAULT_MEMBER_JOIN_WELCOME
    member_name = f"{new_owner.first_name} {new_owner.last_name}".strip()
    network = (network_name or "").strip() or (new_owner.zone_id or "").strip() or "network"
    return (
        raw.replace("{first_name}", new_owner.first_name or "")
        .replace("{last_name}", new_owner.last_name or "")
        .replace("{member_name}", member_name)
        .replace("{member name}", member_name)
        .replace("{network_name}", network)
        .replace("{network name}", network)
    )


# A visitor who is not signed in has no name, and has not joined.
VISITOR_NAME = "neighbour"
_NAME_PLACEHOLDER = r"\{(?:member_name|member name|first_name|last_name)\}"
# One name, or names side by side such as "{first_name} {last_name}".
_VISITOR_NAMES = re.compile(_NAME_PLACEHOLDER + r"(?:[ \t]+" + _NAME_PLACEHOLDER + r")*")
# "{member_name} has joined", as in the default message.
_VISITOR_JOINED = re.compile(
    _VISITOR_NAMES.pattern + r"[ \t]+(?:has[ \t]+)?(?:just[ \t]+|now[ \t]+)?joined\b"
)


def _sentence_start(text: str, index: int) -> bool:
    before = text[:index].rstrip(" \t")
    return not before or before[-1] in ".!?\n"


def _visitor_words(words: str):
    def replace(match: re.Match[str]) -> str:
        if _sentence_start(match.string, match.start()):
            return words[:1].upper() + words[1:]
        return words

    return replace


def render_visitor_welcome(*, network_name: str, template: str | None = None) -> str:
    """The welcome template for a visitor who is not signed in.

    "{member_name} has joined" becomes "you can join", and any other name
    becomes "neighbour", so "Welcome! {member_name} has joined the
    {network_name}." reads "Welcome! You can join the Maple Watch."
    """
    raw = (template or "").strip() or DEFAULT_MEMBER_JOIN_WELCOME
    network = (network_name or "").strip() or "network"
    text = _VISITOR_JOINED.sub(_visitor_words("you can join"), raw)
    text = _VISITOR_NAMES.sub(_visitor_words(VISITOR_NAME), text)
    return text.replace("{network_name}", network).replace("{network name}", network)


def _resolve_account_admin(db: Session, new_owner: Owner) -> Owner | None:
    admin = db.get(Owner, account_root_id(new_owner))
    if admin is None or admin.role != OwnerRole.ADMINISTRATOR:
        return None
    return admin


def _admin_welcome_template(admin: Owner) -> str:
    configured = getattr(admin, "member_join_welcome", None)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return DEFAULT_MEMBER_JOIN_WELCOME


def member_join_welcome_text(db: Session, new_owner: Owner) -> str | None:
    """Render the network admin's welcome for a member who just joined.

    The text is returned only to the joiner (in the join or register response).
    It is not saved as a message, broadcast to other members, or sent to the
    admin's smart home hub. Returns ``None`` when the owner is not a network
    member.
    """
    if new_owner.role != OwnerRole.USER:
        return None

    admin = _resolve_account_admin(db, new_owner)
    if admin is None:
        return None

    network_name = (admin.zone_id or new_owner.zone_id or "").strip()
    return render_member_join_welcome(
        new_owner,
        network_name=network_name,
        template=_admin_welcome_template(admin),
    )
