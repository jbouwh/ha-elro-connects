"""Constants for the Elro Connects integration."""

DOMAIN = "elro_connects"

DEFAULT_INTERVAL = 15
DEFAULT_PORT = 1025

CONF_CONNECTOR_ID = "connector_id"
CONF_HUB_TYPE = "hub_type"

# Entries without a hub type are K1 connectors
HUB_K1 = "k1"
HUB_K2 = "k2"
HUB_MODELS = {HUB_K1: "K1 (SF40GA)", HUB_K2: "K2 (SF50GA)"}

# The elro library has no constant for the gas alarm device type
ALARM_GAS = "GAS_ALARM"
TEMPERATURE_SENSOR = "TEMPERATURE_SENSOR"

ELRO_CONNECTS_NEW_DEVICE = "elro_connnects_new_dev_{}"
