"""Approved, package-local bank parsers."""

from .bank_of_scotland import BankOfScotlandPlugin
from .chase import ChasePlugin
from .baader import BaaderPlugin
from .fnz_finvesto import FnzFinvestoPlugin
from .deka import DekaQuartalsberichtPlugin
from .comdirect import ComdirectFinanzreportPlugin, ComdirectPlugin
from .comdirect_pp import ComdirectPPPlugin
from .ing import IngPlugin
from .miles_and_more import MilesAndMorePlugin
from .pbb import PbbDirektPlugin
from .renault import RenaultPlugin

__all__ = ["BaaderPlugin", "BankOfScotlandPlugin", "ChasePlugin", "ComdirectFinanzreportPlugin", "ComdirectPlugin", "ComdirectPPPlugin", "FnzFinvestoPlugin", "DekaQuartalsberichtPlugin", "IngPlugin", "MilesAndMorePlugin", "PbbDirektPlugin", "RenaultPlugin"]

