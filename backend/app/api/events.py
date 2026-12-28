from uuid import UUID

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from app.api import api_error
from app.services import activity_service
from app.services.activity_service import DEFAULT_EVENT_LIMIT, MAX_EVENT_LIMIT

bp = Blueprint("api_events", __name__)


@bp.get("")
@login_required
def list_events():
    try:
        limit = int(request.args.get("limit", DEFAULT_EVENT_LIMIT))
    except ValueError:
        return api_error(400, "limit must be an integer.")
    if not 1 <= limit <= MAX_EVENT_LIMIT:
        return api_error(400, f"limit must be between 1 and {MAX_EVENT_LIMIT}.")

    items = activity_service.list_events(current_user, limit=limit)
    return jsonify({
        "items": [e.to_dict() for e in items],
        "limit": limit,
        "total": len(items),
    })


@bp.get("/<uuid:event_id>")
@login_required
def get_event(event_id: UUID):
    event = activity_service.get_owned_event(current_user, event_id)
    if event is None:
        return api_error(404, "Event not found.")
    return jsonify({"event": event.to_dict()})
