# ElderCare Connect — Lab 05: Building Microservices with Structured Data Exchange

**SIA Group 6:** Abe · Asilo · Bermudez · Enriquez · Guinto · Tania
**Course project:** ElderCare Connect — An Integrated Community-Based Elderly Health Monitoring and Emergency Response Platform (UN SDG 3, Target 3.8)

---

## 1. Project Overview

Many elderly Filipinos living independently or with part-time caregivers lack a reliable way for family members and local clinics to notice a developing health problem — a missed medication, an abnormal blood pressure reading, or a spike in outdoor heat — before it becomes an emergency. **ElderCare Connect** addresses this by combining daily caregiver-submitted health check-ins with live environmental risk data into a single prioritized triage view that clinic staff can act on.

For this lab, our group implemented a **small but functionally complete slice** of the full ElderCare Connect architecture: the **Daily Check-In Logger Service** and the **Clinic Risk Queue Service**, communicating through REST, JSON, and XML, exactly as they would in the full platform described in our project proposal (Sections 6–11).

## 2. Microservice Architecture

| Service | Responsibility | Why Separated? |
|---|---|---|
| **Daily Check-In Logger Service** (Service A) | Accepts, validates, and stores caregiver-submitted vitals (blood pressure, temperature, mobility notes, medication status) and timestamps each entry. Owns all check-in history. | Check-in traffic spikes at specific times of day (morning/evening care routines) and is a pure data-capture concern, unrelated to notification or triage logic — it needs to scale, fail, and deploy independently. |
| **Clinic Risk Queue Service** (Service B) | Aggregates a patient's latest vitals with environmental risk (weather) into a single weighted score and produces a prioritized triage queue for clinic staff. Owns all risk scores and triage status. | Clinical triage is a distinct business capability with its own data ownership (risk scores, triage status) and its own read pattern (clinic staff polling the queue throughout business hours), separate from how check-ins are captured. |

This mirrors the full 3-service decomposition in our approved project proposal (Daily Check-In Logger, Family Alert & Notification, Clinic Risk Queue); the Family Alert & Notification Service was left out of this lab's scope only because the assignment requires just two services to demonstrate the integration pattern.

An **API Gateway** (`gateway/app.py`, port `5000`) sits in front of both services and provides a single entry point for Postman/clients, forwarding `Content-Type` and `Accept` headers unchanged so JSON/XML negotiation still works through it.

## 3. Architecture Diagram

See [`docs/architecture/microservice-architecture.png`](docs/architecture/microservice-architecture.png) (source: `microservice-architecture.svg`).

```
 Client / Postman
        |
        v
   API Gateway (:5000)
        |
  +-----+-----------------------+
  |                              |
  v                              v
Service A                    Service B
Daily Check-In Logger        Clinic Risk Queue Service
(:5001)  <------------------  (:5002)
        GET /api/patients/{id}/history
        Accept: application/json
  |                              |
  v                              v
Check-In DB (owned)      Risk Assessment DB (owned)
                                  |
                                  v
                         OpenWeatherMap API
                         (mocked for this lab)
```

## 4. API Documentation

### Daily Check-In Logger Service — `http://localhost:5001`

| Method | Endpoint | Purpose | Input | Response |
|---|---|---|---|---|
| GET | `/health` | Checks whether the service is running | — | `200` service status JSON |
| POST | `/api/checkins` | Creates a new daily check-in from a caregiver | JSON or XML body: `patientId`, `caregiverName`, `systolicBP`, `diastolicBP`, `temperatureC`, `mobilityNotes` (opt.), `medicationTaken` (opt.) | `201` created check-in, in the same format submitted |
| GET | `/api/checkins/{id}` | Retrieves a single check-in | `Accept: application/json` or `application/xml` | `200` check-in, or `404` |
| GET | `/api/patients/{id}/history` | Retrieves a patient's full check-in history (also used internally by Service B) | `Accept: application/json` or `application/xml` | `200` history list, or `404` |

### Clinic Risk Queue Service — `http://localhost:5002`

| Method | Endpoint | Purpose | Input | Response |
|---|---|---|---|---|
| GET | `/health` | Checks whether the service is running | — | `200` service status JSON |
| POST | `/api/risk-assessments` | **Main integration endpoint.** Computes a new triage-queue entry for a patient by calling Service A for the latest vitals and combining them with weather risk | JSON or XML body: `patientId`, `zipCode` | `201` created risk assessment, `404` if patient has no check-ins, `503` if Service A is unreachable |
| GET | `/api/clinic/queue` | Retrieves the full prioritized triage queue, highest risk first | `Accept: application/json` or `application/xml` | `200` queue list |
| GET | `/api/risk-assessments/{id}` | Retrieves a single risk assessment | `Accept: application/json` or `application/xml` | `200` assessment, or `404` |

### API Gateway — `http://localhost:5000`

| Method | Endpoint | Routes to |
|---|---|---|
| GET | `/health` | Gateway's own status plus a roll-up of both services' `/health` |
| POST/GET | `/api/checkins`, `/api/checkins/{id}` | Daily Check-In Logger Service |
| GET | `/api/patients/{id}/history` | Daily Check-In Logger Service |
| POST/GET | `/api/risk-assessments`, `/api/risk-assessments/{id}` | Clinic Risk Queue Service |
| GET/POST | `/api/clinic/*` | Clinic Risk Queue Service |

## 5. Data Representation

Both services exchange the same logical resource in two equivalent formats. See [`docs/examples/`](docs/examples/) for full samples (`checkin.json` / `checkin.xml` and `risk_assessment.json` / `risk_assessment.xml`).

```json
{
  "checkInId": 1001,
  "patientId": "P-2001",
  "caregiverName": "Liza Fernandez",
  "systolicBP": 148,
  "diastolicBP": 95,
  "temperatureC": 38.4,
  "mobilityNotes": "Mobility restricted, uses walker",
  "medicationTaken": true,
  "timestamp": "2026-08-31T05:17:54.669345+00:00"
}
```

```xml
<?xml version="1.0" encoding="UTF-8"?>
<checkin>
  <checkInId>1001</checkInId>
  <patientId>P-2001</patientId>
  <caregiverName>Liza Fernandez</caregiverName>
  <systolicBP>148</systolicBP>
  <diastolicBP>95</diastolicBP>
  <temperatureC>38.4</temperatureC>
  <mobilityNotes>Mobility restricted, uses walker</mobilityNotes>
  <medicationTaken>true</medicationTaken>
  <timestamp>2026-08-31T05:17:54.669345+00:00</timestamp>
</checkin>
```

`Content-Type` on `POST` requests selects which format is deserialized; `Accept` on `GET` requests selects which format is serialized back (content negotiation, Part 7 of the lab). This is consistent with our project proposal's data exchange plan (Section 10), which specifies JSON as the primary internal format with XML reserved for structured interoperability cases.

## 6. Integration Flow (Part 8)

The core service-to-service transaction is triggered by `POST /api/risk-assessments` on the **Clinic Risk Queue Service**:

1. Clinic Risk Queue Service validates the incoming request (`patientId`, `zipCode`).
2. It initiates an HTTP `GET /api/patients/{patientId}/history` request to the **Daily Check-In Logger Service**, with `Accept: application/json`.
3. The Daily Check-In Logger Service processes the request and serializes the patient's check-in history to JSON.
4. The JSON representation is transmitted back over HTTP.
5. The Clinic Risk Queue Service deserializes the response and extracts the latest check-in.
6. It combines the vitals from that check-in with a weather risk factor (a deterministic mock standing in for the OpenWeatherMap API described in Section 11 of our proposal) to compute a `totalRiskScore` and `riskLevel`, then persists and returns the resulting triage-queue entry — a meaningful business operation that could not be completed without the data obtained from Service A.

If the Daily Check-In Logger Service is unreachable at that moment, the Clinic Risk Queue Service does not crash — it catches the connection failure and returns a structured `503 DEPENDENT_SERVICE_UNAVAILABLE` response instead (see Postman request **13**).

## 7. Error Handling (Part 10)

| Scenario | HTTP Status | Error Code |
|---|---|---|
| Missing required field | 400 | `VALIDATION_ERROR` |
| Malformed JSON body | 400 | `MALFORMED_REQUEST` |
| Malformed XML body | 400 | `MALFORMED_REQUEST` |
| Invalid data (e.g. BP/temperature out of physiological range) | 400 | `VALIDATION_ERROR` |
| Resource does not exist | 404 | `NOT_FOUND` |
| Duplicate check-in for the same patient/day, or an open triage item already exists | 409 | `DUPLICATE_CHECKIN` / `DUPLICATE_ASSESSMENT` |
| Unsupported `Content-Type` | 415 | `UNSUPPORTED_MEDIA_TYPE` |
| Dependent service (Service A) unreachable during integration | 503 | `DEPENDENT_SERVICE_UNAVAILABLE` |

Every error returns a structured JSON body, e.g.:

```json
{ "error": "VALIDATION_ERROR", "field": "temperatureC", "message": "temperatureC is required" }
```

## 8. Installation and Execution

**Requirements:** Python 3.10+

```bash
# From the repository root
pip install -r requirements.txt

# Terminal 1 — Daily Check-In Logger Service
python3 service-a-checkin/app.py        # http://localhost:5001

# Terminal 2 — Clinic Risk Queue Service
python3 service-b-riskqueue/app.py      # http://localhost:5002

# Terminal 3 — API Gateway
python3 gateway/app.py                  # http://localhost:5000
```

Each service can also be installed/run independently using the `requirements.txt` inside its own folder.

## 9. Testing

Import [`postman/ElderCare_Connect_Lab05.postman_collection.json`](postman/ElderCare_Connect_Lab05.postman_collection.json) into Postman. It contains 17 requests: health checks, JSON/XML create and retrieve operations, all required error scenarios, the full Service A → Service B integration transaction, and a request to demonstrate the `503` failure path (stop Service A first, then send it). Run requests **05**/**06** before **03**/**04**/**12**/**13** so a check-in exists to retrieve or reference. All requests can be sent through the gateway (`{{gatewayUrl}}`) or directly against a service (`{{serviceAUrl}}` / `{{serviceBUrl}}`) using the collection variables.

## 10. Repository Structure

```
eldercare-connect-group6-lab06/
├── service-a-checkin/
│   ├── app.py
│   └── requirements.txt
├── service-b-riskqueue/
│   ├── app.py
│   └── requirements.txt
├── gateway/
│   ├── app.py
│   └── requirements.txt
├── docs/
│   ├── architecture/
│   │   ├── microservice-architecture.svg
│   │   └── microservice-architecture.png
│   └── examples/
│       ├── checkin.json
│       ├── checkin.xml
│       ├── risk_assessment.json
│       └── risk_assessment.xml
├── postman/
│   └── ElderCare_Connect_Lab05.postman_collection.json
├── Lab05_Report_Group6.pdf
├── .gitignore
├── requirements.txt
└── README.md
```
