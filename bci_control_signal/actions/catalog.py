"""Compatibility import for the arm-owned action catalog."""
from bci_control_arm.actions.catalog import (  # noqa: F401
    CONTROL_COMMAND_LABELS, DEFAULT_PATH, bridge_field_names, execution_groups, load, save,
    smbridge_output_catalog, validate_catalog, validate_step,
)
from bci_control_arm.actions.reciprocating import PROFILE_LABELS
