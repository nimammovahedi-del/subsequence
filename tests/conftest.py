"""Tests measure the rule output, so the model labels committed under
labels/ must not leak into them. Tests that exercise labels pass their own
directory explicitly."""
import os
import tempfile

os.environ.setdefault("SUBSEQUENCE_LABELS", tempfile.mkdtemp(prefix="subsequence-no-labels-"))
