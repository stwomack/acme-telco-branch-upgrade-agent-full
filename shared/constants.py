"""Names shared by the telecom API and its clients."""

# Inventory lookups. Each is one read-only tool and one Activity.
LOOKUP_CURRENT_SERVICE_SPEED = "current_service_speed"
LOOKUP_CIRCUIT_CAPACITY = "circuit_capacity"
LOOKUP_ROUTER_CAPACITY = "router_capacity"
LOOKUPS = (LOOKUP_CURRENT_SERVICE_SPEED, LOOKUP_CIRCUIT_CAPACITY, LOOKUP_ROUTER_CAPACITY)

# Request headers that tie a downstream request to the Activity attempt making it.
HEADER_CASE_ID = "X-Case-Id"
HEADER_ACTIVITY_ID = "X-Activity-Id"
HEADER_ACTIVITY_ATTEMPT = "X-Activity-Attempt"

# Per-case lookup faults the presenter can select.
FAULT_ST_LOUIS_CURRENT_SPEED = "st_louis_current_speed"
FAULT_TULSA_ROUTER_CAPACITY = "tulsa_router_capacity"
LOOKUP_FAULTS = {
    FAULT_ST_LOUIS_CURRENT_SPEED: ("st-louis", LOOKUP_CURRENT_SERVICE_SPEED),
    FAULT_TULSA_ROUTER_CAPACITY: ("tulsa", LOOKUP_ROUTER_CAPACITY),
}
DEFAULT_LOOKUP_FAULTS = {FAULT_ST_LOUIS_CURRENT_SPEED: True, FAULT_TULSA_ROUTER_CAPACITY: False}
FAULT_FAILURES_BEFORE_SUCCESS = 4

# Error codes in telecom API error bodies. None of these is retryable.
ERROR_UNKNOWN_SITE = "unknown_site"
ERROR_RECORD_UNAVAILABLE = "record_unavailable"
ERROR_VALUE_MISSING = "value_missing"
ERROR_MISSING_CASE_ID = "missing_case_id"
ERROR_LOOKUP_FAULT = "injected_lookup_fault"
