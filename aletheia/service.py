"""Every operation Aletheia offers. The tool interface and the command line are
thin wrappers over this module; all authority checks and all business rules
live here, and every change goes through the ledger.

Service is made of parts, one module per concern (`*svc.py`), over what they
share (`svcbase.py`)."""

from __future__ import annotations

from .adminsvc import AdminMixin
from .agentwork import AgentWorkMixin
from .breachsvc import BreachMixin
from .calibrationsvc import CalibrationMixin
from .conditionsvc import ConditionMixin
from .controlsvc import ControlMixin
from .decisionsvc import DecisionMixin
from .driversvc import DriverMixin
from .feedsvc import FeedMixin
from .humansvc import HumanMixin
from .notifysvc import NotifyMixin
from .proposalsvc import ProposalMixin
from .readsvc import ReadMixin
from .signalsvc import SignalMixin
from .svcbase import (  # noqa: F401 - re-exported
    AGENT_WRITES,
    CONNECTOR,
    DUPLICATE_LIKELY,
    ROLES,
    SCHEDULER,
    SIMILAR_ENOUGH,
    ServiceBase,
    _cursor_key,
)


class Service(
    AdminMixin,
    ReadMixin,
    ConditionMixin,
    ProposalMixin,
    HumanMixin,
    BreachMixin,
    SignalMixin,
    CalibrationMixin,
    DecisionMixin,
    DriverMixin,
    ControlMixin,
    NotifyMixin,
    FeedMixin,
    AgentWorkMixin,
    ServiceBase,
):
    """Every operation Aletheia offers."""
