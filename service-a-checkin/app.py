"""
ElderCare Connect - Daily Check-In Logger Service (Service A)
--------------------------------------------------------------
Business Responsibility:
    Accepts, validates, and stores daily health observations (vitals,
    medication logs, mobility notes) submitted by caregivers, and
    timestamps every entry to support trend analysis. Owns all
    check-in history and patient baseline metrics.

Runs independently on: http://localhost:5001

Implements (per Lab 05 requirements):
    - Health check endpoint
    - Resource retrieval endpoints (JSON/XML content negotiation)
    - Resource creation endpoint (JSON and XML deserialization)
    - Input validation and structured error handling
    - Serves as the "Service B" callee in the Service-to-Service
      integration flow (Clinic Risk Queue Service calls this service
      to retrieve a patient's latest check-in before computing risk).
"""

from flask import Flask, request, Response
from datetime import datetime, timezone
from xml.etree import ElementTree as ET
from xml.etree.ElementTree import ParseError
import itertools

app = Flask(__name__)

# ---------------------------------------------------------------------------
# In-memory "database" (owned exclusively by this service, per Section 9 of
# the ElderCare Connect proposal: each microservice owns its own datastore).
# ---------------------------------------------------------------------------
CHECKINS = {}
_id_counter = itertools.count(1001)

REQUIRED_FIELDS = ["patientId", "caregiverName", "systolicBP", "diastolicBP", "temperatureC"]


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------
def checkin_to_dict(c):
    return {
        "checkInId": c["checkInId"],
        "patientId": c["patientId"],
        "caregiverName": c["caregiverName"],
        "systolicBP": c["systolicBP"],
        "diastolicBP": c["diastolicBP"],
        "temperatureC": c["temperatureC"],
        "mobilityNotes": c.get("mobilityNotes", ""),
        "medicationTaken": c.get("medicationTaken", False),
        "timestamp": c["timestamp"],
    }


def checkin_to_xml_element(c):
    root = ET.Element("checkin")
    for key, value in checkin_to_dict(c).items():
        child = ET.SubElement(root, key)
        child.text = str(value).lower() if isinstance(value, bool) else str(value)
    return root


def checkin_to_xml_string(c):
    return ET.tostring(checkin_to_xml_element(c), encoding="unicode", xml_declaration=False)


def history_to_xml_string(patient_id, records):
    root = ET.Element("checkinHistory")
    root.set("patientId", str(patient_id))
    for c in records:
        root.append(checkin_to_xml_element(c))
    return ET.tostring(root, encoding="unicode", xml_declaration=False)


def xml_to_checkin_dict(xml_text):
    """Deserialize an incoming <checkin> XML payload into a plain dict."""
    root = ET.fromstring(xml_text)
    data = {}
    for child in root:
        tag, text = child.tag, (child.text or "").strip()
        if tag in ("systolicBP", "diastolicBP"):
            data[tag] = int(text)
        elif tag == "temperatureC":
            data[tag] = float(text)
        elif tag == "medicationTaken":
            data[tag] = text.lower() == "true"
        else:
            data[tag] = text
    return data


def error_response(status, error_code, message, field=None):
    """Structured JSON error, per Lab 05 Part 10 required format."""
    body = {"error": error_code, "message": message}
    if field:
        body["field"] = field
    return Response(
        response=_dumps(body),
        status=status,
        mimetype="application/json",
    )


def _dumps(obj):
    import json
    return json.dumps(obj)


def wants_xml():
    accept = request.headers.get("Accept", "application/json")
    return "application/xml" in accept and "application/json" not in accept.split(",")[0]


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.route("/health", methods=["GET"])
def health():
    return {"service": "Daily Check-In Logger Service", "status": "UP", "port": 5001}, 200


# ---------------------------------------------------------------------------
# POST /api/checkins  -- create a new check-in (JSON or XML)
# ---------------------------------------------------------------------------
@app.route("/api/checkins", methods=["POST"])
def create_checkin():
    content_type = request.headers.get("Content-Type", "")

    # --- Content-Type handling -------------------------------------------------
    if "application/json" not in content_type and "application/xml" not in content_type and "text/xml" not in content_type:
        return error_response(415, "UNSUPPORTED_MEDIA_TYPE",
                               "Content-Type must be application/json or application/xml")

    # --- Deserialization ---------------------------------------------------
    try:
        if "application/json" in content_type:
            data = request.get_json(force=False, silent=False)
            if data is None:
                raise ValueError("empty body")
        else:
            data = xml_to_checkin_dict(request.get_data(as_text=True))
    except (ParseError, ValueError, TypeError) as exc:
        media = "XML" if ("xml" in content_type) else "JSON"
        return error_response(400, "MALFORMED_REQUEST", f"Malformed {media} body: {exc}")

    # --- Validation ----------------------------------------------------------
    for field in REQUIRED_FIELDS:
        if field not in data or data[field] in (None, ""):
            return error_response(400, "VALIDATION_ERROR", f"{field} is required", field=field)

    try:
        systolic = int(data["systolicBP"])
        diastolic = int(data["diastolicBP"])
        temperature = float(data["temperatureC"])
    except (ValueError, TypeError):
        return error_response(400, "VALIDATION_ERROR",
                               "systolicBP/diastolicBP must be integers and temperatureC must be a number")

    if not (40 <= systolic <= 260) or not (30 <= diastolic <= 160):
        return error_response(400, "VALIDATION_ERROR",
                               "Blood pressure values are outside a physiologically valid range",
                               field="systolicBP/diastolicBP")
    if not (25.0 <= temperature <= 45.0):
        return error_response(400, "VALIDATION_ERROR",
                               "temperatureC is outside a physiologically valid range",
                               field="temperatureC")

    # --- Duplicate / conflict check -------------------------------------------
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for c in CHECKINS.values():
        if c["patientId"] == data["patientId"] and c["timestamp"].startswith(today):
            return error_response(409, "DUPLICATE_CHECKIN",
                                   f"A check-in for patient {data['patientId']} already exists for {today}")

    # --- Persist ---------------------------------------------------------------
    checkin_id = next(_id_counter)
    record = {
        "checkInId": checkin_id,
        "patientId": data["patientId"],
        "caregiverName": data["caregiverName"],
        "systolicBP": systolic,
        "diastolicBP": diastolic,
        "temperatureC": temperature,
        "mobilityNotes": data.get("mobilityNotes", ""),
        "medicationTaken": bool(data.get("medicationTaken", False)),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    CHECKINS[checkin_id] = record

    # --- Serialize response matching the request's preferred format ------------
    if "application/xml" in content_type:
        return Response(checkin_to_xml_string(record), status=201, mimetype="application/xml")
    return Response(_dumps(checkin_to_dict(record)), status=201, mimetype="application/json")


# ---------------------------------------------------------------------------
# GET /api/checkins/<id> -- content negotiation (JSON default, XML on request)
# ---------------------------------------------------------------------------
@app.route("/api/checkins/<int:checkin_id>", methods=["GET"])
def get_checkin(checkin_id):
    record = CHECKINS.get(checkin_id)
    if not record:
        return error_response(404, "NOT_FOUND", f"Check-in {checkin_id} was not found")

    accept = request.headers.get("Accept", "application/json")
    if "application/xml" in accept:
        return Response(checkin_to_xml_string(record), status=200, mimetype="application/xml")
    return Response(_dumps(checkin_to_dict(record)), status=200, mimetype="application/json")


# ---------------------------------------------------------------------------
# GET /api/patients/<id>/history -- used internally by Clinic Risk Queue Service
# ---------------------------------------------------------------------------
@app.route("/api/patients/<patient_id>/history", methods=["GET"])
def get_patient_history(patient_id):
    records = sorted(
        [c for c in CHECKINS.values() if str(c["patientId"]) == str(patient_id)],
        key=lambda r: r["timestamp"],
        reverse=True,
    )
    if not records:
        return error_response(404, "NOT_FOUND", f"No check-in history found for patient {patient_id}")

    accept = request.headers.get("Accept", "application/json")
    if "application/xml" in accept:
        return Response(history_to_xml_string(patient_id, records), status=200, mimetype="application/xml")
    return Response(
        _dumps({"patientId": patient_id, "count": len(records), "history": [checkin_to_dict(r) for r in records]}),
        status=200,
        mimetype="application/json",
    )


# ---------------------------------------------------------------------------
# Global fallback handlers so bad client input never crashes the service
# ---------------------------------------------------------------------------
@app.errorhandler(404)
def handle_404(_e):
    return error_response(404, "NOT_FOUND", "The requested resource does not exist on this service")


@app.errorhandler(405)
def handle_405(_e):
    return error_response(400, "METHOD_NOT_ALLOWED", "HTTP method not allowed for this endpoint")


@app.errorhandler(Exception)
def handle_uncaught(e):
    return error_response(400, "BAD_REQUEST", f"Request could not be processed: {e}")


if __name__ == "__main__":
    print("Daily Check-In Logger Service running on http://localhost:5001")
    app.run(host="0.0.0.0", port=5001, debug=False)
