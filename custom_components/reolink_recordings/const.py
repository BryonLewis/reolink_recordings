"""Constants for the Reolink Recordings integration."""

DOMAIN = "reolink_recordings"

CONF_ARCHIVE_ENABLED = "archive_enabled"
DEFAULT_ARCHIVE_ENABLED = True
CONF_RETENTION_DAYS = "retention_days"
DEFAULT_RETENTION_DAYS = 7
ARCHIVE_INDEX_VERSION = 1
ARCHIVE_DIRNAME = "archive"

# Configuration
DEFAULT_SCAN_INTERVAL = 15  # minutes
DEFAULT_STORAGE_PATH = "reolink_recordings"
CONF_ACCESS_TOKEN = "access_token"
CONF_STORAGE_PATH = "storage_path"
CONF_ENABLE_CACHING = "enable_caching"
DEFAULT_ENABLE_CACHING = True
# Media player configuration completely removed - always using direct Media Source API

# Snapshot format options
CONF_SNAPSHOT_FORMAT = "snapshot_format"
SNAPSHOT_FORMAT_GIF = "gif"
SNAPSHOT_FORMAT_JPG = "jpg"
SNAPSHOT_FORMAT_BOTH = "both"
DEFAULT_SNAPSHOT_FORMAT = SNAPSHOT_FORMAT_GIF

# Resolution preference options
CONF_RESOLUTION_PREFERENCE = "resolution_preference"
RESOLUTION_HIGH = "high"
RESOLUTION_LOW = "low"
DEFAULT_RESOLUTION_PREFERENCE = RESOLUTION_HIGH

# Event-driven discovery options
CONF_UPLOAD_DELAY = "upload_delay"
DEFAULT_UPLOAD_DELAY = 30  # seconds to wait after motion ends before checking for new recordings
CONF_ENABLE_EVENT_DRIVEN = "enable_event_driven"
DEFAULT_ENABLE_EVENT_DRIVEN = True

# Data keys
DATA_COORDINATOR = "coordinator"
DATA_HUB_ID = "hub_id"

# Events
EVENT_RECORDING_UPDATED = "reolink_recordings_updated"

# Motion sensor mapping
CONF_MOTION_SENSOR_MAPPING = "motion_sensor_mapping"
