"""Host capture budgets, timestamp representation, and processing policies.

These are host resource limits and processing defaults, not board sampling or
MUX timing. Board-dependent acquisition parameters belong to board profiles.
"""

# Raw input uses the queue defaults; decoded NumPy batches have a larger budget.
ACQUISITION_QUEUE_DEFAULT_MAX_BYTES = 16 * 1024 * 1024
ACQUISITION_QUEUE_DEFAULT_MAX_ITEMS = 2048
ACQUISITION_QUEUE_WAIT_TIMEOUT_SEC = 0.02
ACQUISITION_WORKER_QUEUE_MAX_BYTES = 32 * 1024 * 1024
ACQUISITION_BASELINE_PENDING_MAX_BYTES = 64 * 1024 * 1024

# The timed frame format carries an unsigned 32-bit microsecond counter.
DEVICE_TIMESTAMP_BITS = 32
DEVICE_TIMESTAMP_MASK = (1 << DEVICE_TIMESTAMP_BITS) - 1
DEVICE_TIMESTAMP_HALF_RANGE_US = 1 << (DEVICE_TIMESTAMP_BITS - 1)
# Longer delivered intervals are ambiguous and interrupt the capture.
DEVICE_TIMESTAMP_MAX_INTERVAL_US = 60_000_000

# Estimate the normal sweep period from 100 intervals (101 observations).
ACQUISITION_INITIAL_TIMING_SWEEPS = 101
ACQUISITION_MIN_NOMINAL_PERIOD_SEC = 1e-6
ACQUISITION_GAP_MIN_INTERVAL_SEC = 10e-6
ACQUISITION_GAP_PERIOD_MULTIPLIER = 3

# Preserve two endpoints and at least one min/max pair per displayed segment.
ACQUISITION_ENVELOPE_MIN_SEGMENT_POINTS = 4
# Worker force-result publication limit, independent of sample processing rate.
ACQUISITION_FORCE_RENDER_INTERVAL_SEC = 0.2
