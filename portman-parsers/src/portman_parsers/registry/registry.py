"""Deterministic registry without filesystem discovery."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol, runtime_checkable

from portman_parsers.api import Detection, Evidence, Issue, IssueNature, IssueSeverity, ParsedDocument, PdfDocument

from .allowlist import APPROVED_PLUGINS, PluginMetadata


class UnknownPluginError(LookupError):
    pass


class AmbiguousDetectionError(RuntimeError):
    pass


class HandlerNotImplementedError(NotImplementedError):
    pass


@runtime_checkable
class ParserPlugin(Protocol):
    metadata: PluginMetadata

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]: ...

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument: ...


@dataclass(frozen=True, slots=True)
class MetadataOnlyPlugin:
    metadata: PluginMetadata

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        return ()

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        raise HandlerNotImplementedError(
            f"NOT_IMPLEMENTED: {self.metadata.plugin_id}/{detection.handler_id}")


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, ParserPlugin] = {}

    def register(self, plugin: ParserPlugin) -> None:
        plugin_id = plugin.metadata.plugin_id
        if plugin_id not in {item.plugin_id for item in APPROVED_PLUGINS}:
            raise UnknownPluginError(f"plugin is not approved: {plugin_id}")
        if plugin_id in self._plugins:
            raise ValueError(f"plugin already registered: {plugin_id}")
        expected = next(item for item in APPROVED_PLUGINS if item.plugin_id == plugin_id)
        if plugin.metadata != expected:
            raise ValueError(f"plugin metadata differs from the approved contract: {plugin_id}")
        self._plugins[plugin_id] = plugin

    def plugin(self, plugin_id: str) -> ParserPlugin:
        try:
            return self._plugins[plugin_id]
        except KeyError as exc:
            raise UnknownPluginError(plugin_id) from exc

    def handler_status(self, plugin_id: str, handler_id: str) -> str:
        metadata = next((item for item in APPROVED_PLUGINS if item.plugin_id == plugin_id), None)
        handler = next((item for item in metadata.handlers if item.handler_id == handler_id), None) if metadata else None
        if handler is None:
            raise UnknownPluginError(f"unknown handler: {plugin_id}/{handler_id}")
        return handler.readiness

    def metadata(self) -> tuple[PluginMetadata, ...]:
        return tuple(self._plugins[key].metadata for key in sorted(self._plugins))

    def detect(self, document: PdfDocument) -> tuple[Detection, ...]:
        found = [detection for key in sorted(self._plugins)
                 for detection in self._plugins[key].detect(document)]
        return tuple(sorted(found, key=lambda item: (
            -item.confidence, item.plugin_id, item.handler_id)))

    def select(self, document: PdfDocument, minimum: Decimal = Decimal("0.70")) -> Detection | None:
        candidates = [item for item in self.detect(document) if item.confidence >= minimum]
        if not candidates:
            return None
        best = candidates[0]
        tied = [item for item in candidates if item.confidence == best.confidence]
        unique = {(item.plugin_id, item.handler_id) for item in tied}
        if len(unique) > 1:
            choices = ", ".join(f"{plugin}/{handler}" for plugin, handler in sorted(unique))
            raise AmbiguousDetectionError(f"ambiguous detection at {best.confidence}: {choices}")
        return best

    def parse(self, document: PdfDocument, detection: Detection) -> ParsedDocument:
        plugin = self.plugin(detection.plugin_id)
        handler = next((item for item in plugin.metadata.handlers
                        if item.handler_id == detection.handler_id), None)
        if handler is None:
            raise UnknownPluginError(
                f"unknown handler: {detection.plugin_id}/{detection.handler_id}")
        if not handler.implemented or isinstance(plugin, MetadataOnlyPlugin):
            raise HandlerNotImplementedError(
                f"NOT_IMPLEMENTED: {detection.plugin_id}/{detection.handler_id}")
        try:
            return plugin.parse(document, detection)
        except ValueError as exc:
            if detection.plugin_id != "comdirect.finanzreport":
                raise
            return self._handler_error_result(document, detection, plugin, exc)
        except Exception as exc:
            return self._handler_error_result(document, detection, plugin, exc)

    @staticmethod
    def _handler_error_result(document, detection, plugin, exc):
        evidence_id = f"evidence-handler-error-{document.document_id}"
        evidence = Evidence(
            evidence_id, document.document_id, 1, "handler_error",
            f"Handlerfehler: {type(exc).__name__}", document.pages[0].source_ref if document.pages else "",
            document.source_hash, detection.plugin_id, detection.handler_id,
            plugin.metadata.version,
        )
        return ParsedDocument(
            f"result-handler-error-{document.document_id}", document.document_id,
            detection.plugin_id, "unknown", detection.handler_id,
            evidence=(evidence,),
            issues=(Issue(
                f"issue-handler-error-{document.document_id}", "HANDLER_EXCEPTION", IssueSeverity.ERROR,
                "Parserhandler ist bei diesem Beleg fehlgeschlagen; nicht sicher zugeordnete Buchungen wurden nicht übernommen.",
                evidence_id=evidence_id, nature=IssueNature.MISSING_INFORMATION,
            ),),
        )


def metadata_registry() -> PluginRegistry:
    registry = PluginRegistry()
    for metadata in APPROVED_PLUGINS:
        registry.register(MetadataOnlyPlugin(metadata))
    return registry


def default_registry() -> PluginRegistry:
    from portman_parsers.plugins import BaaderPlugin, BankOfScotlandPlugin, ChasePlugin, ComdirectPlugin, ComdirectFinanzreportPlugin, ComdirectPPPlugin, FnzFinvestoPlugin, DekaQuartalsberichtPlugin, IngPlugin, MilesAndMorePlugin, PbbDirektPlugin, RenaultPlugin
    registry = PluginRegistry()
    for metadata in APPROVED_PLUGINS:
        if metadata.plugin_id == "baader.pdf":
            plugin = BaaderPlugin()
        elif metadata.plugin_id == "user.bank-of-scotland-kontoauszug":
            plugin = BankOfScotlandPlugin()
        elif metadata.plugin_id == "chase.kontoauszug":
            plugin = ChasePlugin()
        elif metadata.plugin_id == "miles-and-more.kreditkarte":
            plugin = MilesAndMorePlugin()
        elif metadata.plugin_id == "renault.kontoauszug":
            plugin = RenaultPlugin()
        elif metadata.plugin_id == "user.pbb-direkt":
            plugin = PbbDirektPlugin()
        elif metadata.plugin_id == "user.deka-quartalsbericht":
            plugin = DekaQuartalsberichtPlugin()
        elif metadata.plugin_id == "fnz.finvesto":
            plugin = FnzFinvestoPlugin()
        elif metadata.plugin_id == "user.ing-wertpapiere":
            plugin = IngPlugin()
        elif metadata.plugin_id == "user.comdirect-ertraege":
            plugin = ComdirectPlugin()
        elif metadata.plugin_id == "comdirect.finanzreport":
            plugin = ComdirectFinanzreportPlugin()
        elif metadata.plugin_id == "portfolio-performance.comdirect":
            plugin = ComdirectPPPlugin()
        else:
            plugin = MetadataOnlyPlugin(metadata)
        registry.register(plugin)
    return registry
