"""The ten approved checks, collected once through the plan's stable entry point."""
from tests.test_feedback_isolation_20261121 import (
    test_isolation_smart_ocr_cancel_preserves_siblings,
    test_isolation_normal_commit_rejects_other_panels,
)
from tests.test_feedback_autosave_busy_20261121 import (
    autosave_window,
    test_busy_named_operation_blocks_conflicts,
    test_autosave_unconfirmed_navigation_reopen,
    test_autosave_failure_and_snapshot_order,
)
from tests.test_feedback_history_20261121 import (
    test_history_global_undo_redo_and_branch,
    test_history_controls_drafts_and_hidden_entries,
)
from tests.test_feedback_display_export_20261121 import (
    test_display_default_y_and_manual_override,
    test_display_x_first_preserves_manual_rows,
    test_export_confirmed_panels_single_sheet_roundtrip,
)
