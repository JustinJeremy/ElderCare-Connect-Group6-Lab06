"""
ElderCare Connect - API Gateway
---------------------------------
Provides a single, common entry point for Postman / client applications
so callers never need to know the internal host/port of each
microservice. Routes requests to the correct backend service based on
path prefix, and forwards the Content-Type / Accept headers untouched
so JSON/XML content negotiation still works end-to-end through the
gateway.

Runs on: http://localhost:5000

Routing table:
    /api/checkins*              -> Daily Check-In Logger Service   (5001)
    /api/patients/*/history     -> Daily Check-In Logger Service   (5001)
    /api/clinic/*                -> Clinic Risk Queue Service       (5002)
    /api/risk-assessments*      -> Clinic Risk Queue Service       (5002)
    /health                      -> Gateway's own health, plus a
                                     roll-up of both downstream services
"""

from flask import Flask, request, Response
import requests
import json

app = Flask(__name__)

SERVICE_A_URL = "http://localhost:5001"   # Daily Check-In Logger Service
SERVICE_B_URL = "http://localhost:5002"   # Clinic Risk Queue Service
TIMEOUT_SECONDS = 5

HOP_BY_HOP_HEADERS = {"content-length", "connection", "transfer-encoding", "host"}


def forward(base_url, path):
    target_url = f"{base_url}{path}"
    if request.query_string:
        target_url += f"?{request.query_string.decode()}"

    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP_HEADERS}

    try:
        upstream = requests.request(
            method=request.method,
            url=target_url,
            headers=headers,
            data=request.get_data(),
            timeout=TIMEOUT_SECONDS,
        )
    except requests.exceptions.RequestException:
        return Response(
            response=json.dumps({
                "error": "DEPENDENT_SERVICE_UNAVAILABLE",
                "message": f"Upstream service at {base_url} is unreachable via the API Gateway",
            }),
            status=503,
            mimetype="application/json",
        )

    response_headers = [(k, v) for k, v in upstream.headers.items() if k.lower() not in HOP_BY_HOP_HEADERS]
    return Response(upstream.content, status=upstream.status_code, headers=response_headers)


@app.route("/health", methods=["GET"])
def gateway_health():
    def ping(url):
        try:
            r = requests.get(f"{url}/health", timeout=2)
            return r.json()
        except requests.exceptions.RequestException:
            return {"status": "DOWN"}

    return {
        "service": "API Gateway",
        "status": "UP",
        "port": 5000,
        "downstream": {
            "dailyCheckInLoggerService": ping(SERVICE_A_URL),
            "clinicRiskQueueService": ping(SERVICE_B_URL),
        },
    }, 200


@app.route("/api/checkins", methods=["POST"])
@app.route("/api/checkins/<int:_id>", methods=["GET"])
def route_checkins(_id=None):
    return forward(SERVICE_A_URL, request.path)


@app.route("/api/patients/<path:_rest>", methods=["GET"])
def route_patients(_rest):
    return forward(SERVICE_A_URL, request.path)


@app.route("/api/clinic/<path:_rest>", methods=["GET", "POST"])
def route_clinic(_rest):
    return forward(SERVICE_B_URL, request.path)


@app.route("/api/risk-assessments", methods=["POST"])
@app.route("/api/risk-assessments/<int:_id>", methods=["GET"])
def route_risk_assessments(_id=None):
    return forward(SERVICE_B_URL, request.path)


@app.errorhandler(404)
def not_found(_e):
    return Response(
        json.dumps({"error": "NOT_FOUND", "message": "No route matches this path on the API Gateway"}),
        status=404,
        mimetype="application/json",
    )


if __name__ == "__main__":
    print("API Gateway running on http://localhost:5000")
    app.run(host="0.0.0.0", port=5000, debug=False)
