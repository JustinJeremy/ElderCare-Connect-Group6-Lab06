"""
ElderCare Connect - Clinic Risk Queue Service (Service B)
-----------------------------------------------------------
Business Responsibility:
    Aggregates health anomalies (sourced from the Daily Check-In
    Logger Service) with environmental risk factors (weather) into a
    single weighted risk score, producing a prioritized triage queue
    for clinic staff. Owns all risk scores and triage status.

Runs independently on: http://localhost:5002

Implements (per Lab 05 requirements):
    - Health check endpoint
    - Resource retrieval endpoints (JSON/XML content negotiation)
    - Resource creation endpoint (JSON and XML deserialization)
    - Input validation and structured error handling
    - THE MAIN SERVICE-TO-SERVICE INTEGRATION (Part 8): on
      POST /api/risk-assessments this service calls out to the
      Daily Check-In Logger Service (Service A) over HTTP, GETs the
      patient's check-in history, deserializes the JSON response, and
      uses that data to compute a risk score before persisting it.
    - A lightweight, mocked "OpenWeatherMap" lookup stands in for the
      external weather API described in Section 11 of the ElderCare
      Connect proposal; it is deterministic per zip code so the
      integration and its failure/fallback path can be demonstrated
      without a live external API key.
"""

from flask import Flask, request, Response
from datetime import datetime, timezone
from xml.etree import ElementTree as ET
from xml.etree.ElementTree import ParseError
import itertools
import json
import requests

app = Flask(__name__)

SERVICE_A_BASE_URL = "http://localhost:5001"
REQUEST_TIMEOUT_SECONDS = 3

ASSESSMENTS = {}
_id_counter = itertools.count(9001)

# Deterministic mock of OpenWeatherMap heat-index/typhoon risk per zip code,
# standing in for the live external API described in the project proposal
# (Section 11 - External API and Mashup Plan).
MOCK_WEATHER_RISK_BY_ZIP = {
    "1100": {"condition": "Heatwave Advisory", "heatIndexC": 42.5, "weatherRiskScore": 30},
    "1101": {"condition": "Typhoon Signal No. 2", "heatIndexC": 29.0, "weatherRiskScore": 25},
    "1000": {"condition": "Clear", "heatIndexC": 33.0, "weatherRiskScore": 5},
}
DEFAULT_WEATHER_RISK = {"condition": "Clear", "heatIndexC": 31.0, "weatherRiskScore": 5}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_weather_risk(zip_code):
    return MOCK_WEATHER_RISK_BY_ZIP.get(str(zip_code), DEFAULT_WEATHER_RISK)


def compute_vitals_risk(latest_checkin):
    """Very small rule-based scoring, purely for lab demonstration purposes."""
    score = 0
    if latest_checkin["systolicBP"] >= 140 or latest_checkin["diastolicBP"] >= 90:
        score += 35
    if latest_checkin["temperatureC"] >= 38.0:
        score += 25
    if not latest_checkin.get("medicationTaken", True):
        score += 15
    if str(latest_checkin.get("mobilityNotes", "")).lower().find("restricted") != -1:
        score += 10
    return score


def risk_level_for(score):
    if score >= 70:
        return "CRITICAL"
    if score >= 45:
        return "HIGH"
    if score >= 20:
        return "MODERATE"
    return "LOW"


def assessment_to_dict(a):
    return {
        "assessmentId": a["assessmentId"],
        "patientId": a["patientId"],
        "zipCode": a["zipCode"],
        "vitalsRiskScore": a["vitalsRiskScore"],
        "weatherRiskScore": a["weatherRiskScore"],
        "totalRiskScore": a["totalRiskScore"],
        "riskLevel": a["riskLevel"],
        "weatherCondition": a["weatherCondition"],
        "triageStatus": a["triageStatus"],
        "sourceCheckInId": a["sourceCheckInId"],
        "createdAt": a["createdAt"],
    }


def assessment_to_xml_element(a):
    root = ET.Element("riskAssessment")
    for key, value in assessment_to_dict(a).items():
        child = ET.SubElement(root, key)
        child.text = str(value)
    return root


def assessment_to_xml_string(a):
    return ET.tostring(assessment_to_xml_element(a), encoding="unicode", xml_declaration=False)


def queue_to_xml_string(records):
    root = ET.Element("clinicRiskQueue")
    root.set("count", str(len(records)))
    for a in records:
        root.append(assessment_to_xml_element(a))
    return ET.tostring(root, encoding="unicode", xml_declaration=False)


def xml_to_request_dict(xml_text):
    root = ET.fromstring(xml_text)
    return {child.tag: (child.text or "").strip() for child in root}


def error_response(status, error_code, message, field=None):
    body = {"error": error_code, "message": message}
    if field:
        body["field"] = field
    return Response(response=json.dumps(body), status=status, mimetype="application/json")


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.route("/health", methods=["GET"])
def health():
    return {"service": "Clinic Risk Queue Service", "status": "UP", "port": 5002}, 200


# ---------------------------------------------------------------------------
# POST /api/risk-assessments -- MAIN SERVICE-TO-SERVICE INTEGRATION ENDPOINT
#
#   1. Validates the incoming request (patientId, zipCode)
#   2. Calls Service A: GET /api/patients/{id}/history  (Accept: application/json)
#   3. Deserializes Service A's JSON response
#   4. Combines the patient's latest vitals with mocked weather risk data
#   5. Persists and returns the resulting triage-queue entry
# ---------------------------------------------------------------------------
@app.route("/api/risk-assessments", methods=["POST"])
def create_risk_assessment():
    content_type = request.headers.get("Content-Type", "")

    if "application/json" not in content_type and "xml" not in content_type:
        return error_response(415, "UNSUPPORTED_MEDIA_TYPE",
                               "Content-Type must be application/json or application/xml")

    try:
        if "application/json" in content_type:
            data = request.get_json(force=False, silent=False)
            if data is None:
                raise ValueError("empty body")
        else:
            data = xml_to_request_dict(request.get_data(as_text=True))
    except (ParseError, ValueError, TypeError) as exc:
        media = "XML" if "xml" in content_type else "JSON"
        return error_response(400, "MALFORMED_REQUEST", f"Malformed {media} body: {exc}")

    for field in ("patientId", "zipCode"):
        if field not in data or data[field] in (None, ""):
            return error_response(400, "VALIDATION_ERROR", f"{field} is required", field=field)

    patient_id = data["patientId"]
    zip_code = data["zipCode"]

    # Conflict check: one PENDING triage item per patient at a time
    for a in ASSESSMENTS.values():
        if str(a["patientId"]) == str(patient_id) and a["triageStatus"] == "PENDING":
            return error_response(409, "DUPLICATE_ASSESSMENT",
                                   f"An open triage item already exists for patient {patient_id}")

    # ---- STEP 1-2: Service A initiates request handling is done above.
    # ---- STEP 2: Service B (this service) calls Service A over HTTP -------
    try:
        upstream = requests.get(
            f"{SERVICE_A_BASE_URL}/api/patients/{patient_id}/history",
            headers={"Accept": "application/json"},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except requests.exceptions.RequestException:
        return error_response(503, "DEPENDENT_SERVICE_UNAVAILABLE",
                               "Daily Check-In Logger Service is unreachable; try again shortly")

    # ---- STEP 3: handle Service A's response -------------------------------
    if upstream.status_code == 404:
        return error_response(404, "NOT_FOUND",
                               f"No check-in history found for patient {patient_id} in Daily Check-In Logger Service")
    if upstream.status_code != 200:
        return error_response(503, "DEPENDENT_SERVICE_UNAVAILABLE",
                               "Daily Check-In Logger Service returned an unexpected response")

    upstream_data = upstream.json()  # Deserialize Service A's JSON response
    latest_checkin = upstream_data["history"][0]

    # ---- STEP 4: combine internal vitals risk with external weather risk --
    weather = get_weather_risk(zip_code)
    vitals_score = compute_vitals_risk(latest_checkin)
    total_score = vitals_score + weather["weatherRiskScore"]

    # ---- STEP 5: persist the resulting triage-queue entry ------------------
    assessment_id = next(_id_counter)
    record = {
        "assessmentId": assessment_id,
        "patientId": patient_id,
        "zipCode": zip_code,
        "vitalsRiskScore": vitals_score,
        "weatherRiskScore": weather["weatherRiskScore"],
        "totalRiskScore": total_score,
        "riskLevel": risk_level_for(total_score),
        "weatherCondition": weather["condition"],
        "triageStatus": "PENDING",
        "sourceCheckInId": latest_checkin["checkInId"],
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    ASSESSMENTS[assessment_id] = record

    if "xml" in content_type:
        return Response(assessment_to_xml_string(record), status=201, mimetype="application/xml")
    return Response(json.dumps(assessment_to_dict(record)), status=201, mimetype="application/json")


# ---------------------------------------------------------------------------
# GET /api/clinic/queue -- prioritized triage queue, content negotiation
# ---------------------------------------------------------------------------
@app.route("/api/clinic/queue", methods=["GET"])
def get_queue():
    records = sorted(ASSESSMENTS.values(), key=lambda r: r["totalRiskScore"], reverse=True)
    accept = request.headers.get("Accept", "application/json")
    if "application/xml" in accept:
        return Response(queue_to_xml_string(records), status=200, mimetype="application/xml")
    return Response(
        json.dumps({"count": len(records), "queue": [assessment_to_dict(r) for r in records]}),
        status=200,
        mimetype="application/json",
    )


# ---------------------------------------------------------------------------
# GET /api/risk-assessments/<id> -- content negotiation
# ---------------------------------------------------------------------------
@app.route("/api/risk-assessments/<int:assessment_id>", methods=["GET"])
def get_assessment(assessment_id):
    record = ASSESSMENTS.get(assessment_id)
    if not record:
        return error_response(404, "NOT_FOUND", f"Risk assessment {assessment_id} was not found")

    accept = request.headers.get("Accept", "application/json")
    if "application/xml" in accept:
        return Response(assessment_to_xml_string(record), status=200, mimetype="application/xml")
    return Response(json.dumps(assessment_to_dict(record)), status=200, mimetype="application/json")


# ---------------------------------------------------------------------------
# Global fallback handlers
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
    print("Clinic Risk Queue Service running on http://localhost:5002")
    app.run(host="0.0.0.0", port=5002, debug=False)
