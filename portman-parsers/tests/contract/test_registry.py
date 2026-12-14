from dataclasses import replace
from decimal import Decimal

import pytest

from portman_parsers.api import Detection, ParserHandlerError, PdfDocument, PdfPage
from portman_parsers.registry import (
    APPROVED_PLUGINS,
    BLOCKED_MODULES,
    AmbiguousDetectionError,
    HandlerNotImplementedError,
    PluginRegistry,
    UnknownPluginError,
    metadata_registry,
)


class FakePlugin:
    def __init__(self, metadata, detections=()):
        self.metadata = metadata
        self._detections = detections

    def detect(self, document):
        return self._detections

    def parse(self, document, detection):
        raise AssertionError("not called")


def document():
    return PdfDocument("doc", "hash", (PdfPage(1, "synthetic"),))


def test_allowlist_has_eleven_groups_thirteen_entry_points_and_116_handlers():
    assert len({item.group for item in APPROVED_PLUGINS}) == 11  # 4.76: + Chase; 0.67.0: + Miles & More
    assert len(APPROVED_PLUGINS) == 13
    assert sum(len(item.handlers) for item in APPROVED_PLUGINS) == 116


def test_comdirect_has_three_entry_points():
    assert {item.plugin_id for item in APPROVED_PLUGINS if item.group == "comdirect"} == {
        "user.comdirect-ertraege", "comdirect.finanzreport", "portfolio-performance.comdirect"}


def test_excluded_plugins_are_blocked_and_absent():
    assert BLOCKED_MODULES == {"pbb_direkt", "baader_krypto"}
    assert "user.pbb-direkt" in {item.plugin_id for item in APPROVED_PLUGINS}
    assert all("krypto" not in item.plugin_id for item in APPROVED_PLUGINS)


def test_metadata_placeholders_report_not_implemented():
    registry = metadata_registry()
    metadata = APPROVED_PLUGINS[0]
    handler = metadata.handlers[0]
    detection = Detection(metadata.plugin_id, metadata.version, handler.handler_id,
                          handler.document_type, Decimal("1"))
    with pytest.raises(HandlerNotImplementedError, match="NOT_IMPLEMENTED"):
        registry.parse(document(), detection)


def test_handler_exception_becomes_evidence_backed_error_result():
    metadata = next(item for item in APPROVED_PLUGINS if item.plugin_id == "comdirect.finanzreport")
    handler = metadata.handlers[0]

    for error in (ParserHandlerError("synthetic failure"), RuntimeError("sensitive test text")):
        class BrokenPlugin(FakePlugin):
            def parse(self, document, detection):
                raise error

        registry = PluginRegistry()
        registry.register(BrokenPlugin(metadata))
        detection = Detection(metadata.plugin_id, metadata.version, handler.handler_id,
                              handler.document_type, Decimal("1"))
        result = registry.parse(document(), detection)

        assert not result.events
        assert result.issues[0].code == "HANDLER_EXCEPTION"
        assert result.issues[0].severity.value == "ERROR"
        assert result.issues[0].evidence_id == result.evidence[0].evidence_id
        assert "sensitive test text" not in result.evidence[0].excerpt


def test_registry_rejects_unknown_or_modified_metadata():
    registry = PluginRegistry()
    with pytest.raises(UnknownPluginError):
        registry.register(FakePlugin(replace(APPROVED_PLUGINS[0], plugin_id="pbb.direkt")))
    with pytest.raises(ValueError, match="differs"):
        registry.register(FakePlugin(replace(APPROVED_PLUGINS[0], version="999")))


def test_selection_is_deterministic():
    metadata = APPROVED_PLUGINS[0]
    low = Detection(metadata.plugin_id, metadata.version, metadata.handlers[0].handler_id,
                    "low", Decimal("0.80"))
    high = Detection(metadata.plugin_id, metadata.version, metadata.handlers[0].handler_id,
                     "high", Decimal("0.95"))
    registry = PluginRegistry()
    registry.register(FakePlugin(metadata, (low, high)))
    assert registry.select(document()) == high


def test_ambiguous_top_confidence_is_reported():
    first, second = APPROVED_PLUGINS[:2]
    detections = (
        Detection(first.plugin_id, first.version, first.handlers[0].handler_id, "A", Decimal("0.9")),
        Detection(second.plugin_id, second.version, second.handlers[0].handler_id, "B", Decimal("0.9")),
    )
    registry = PluginRegistry()
    registry.register(FakePlugin(first, detections[:1]))
    registry.register(FakePlugin(second, detections[1:]))
    with pytest.raises(AmbiguousDetectionError, match="ambiguous"):
        registry.select(document())

