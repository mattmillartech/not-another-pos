"""Agent connector review screen as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from typing import Any

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..agent.exchange import ExchangeBusy
from ..agent.protocol import Proposal
from ..domain.sale import Product
from ..services.agent import AgentDesk
from ..services.till import SaveFailed
from .agent_review import AgentReview
from .pictures import decode_picture
from .state import Good, ShellHost

AGENT_POLL = 2000  # milliseconds between checks for newly submitted proposals


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class AgentController(QObject):
    """Composed QObject sub-controller behind AgentScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        products: Callable[[], dict[str, Product]],
        is_locked: Callable[[], bool],
        notify_changed: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._products = products
        self._is_locked = is_locked
        self._notify_changed = notify_changed
        self.review = AgentReview(AgentDesk(host.till, host.till.agent_dir)) if host.till.agent_dir else None
        self.error = ""
        self._reset_needed = self.review is not None
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(AGENT_POLL)
        self.poll_timer.timeout.connect(self.pollAgent)
        self.pollAgent()
        if self.review is not None and QCoreApplication.instance() is not None:
            self.poll_timer.start()

    def stop(self) -> None:
        self.poll_timer.stop()

    def build_view(self) -> dict[str, Any]:
        if self._host.screen() == "agent" and self._host.elevated() and self.review is not None:
            return self.review.view()
        return {}

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        data = self.build_view()
        if data:
            data["agentError"] = self.error
        return data

    @Slot()
    def pollAgent(self) -> None:
        if self.review is None:
            return
        old_error, changed = self.error, False
        try:
            if self._reset_needed:
                with suppress(ExchangeBusy):  # access is revoked; refresh() clears the files later
                    self.review.desk.reset()
                self._reset_needed = False
            changed = self.review.desk.refresh()
            self.error = self.review.desk.problem
        except (ValueError, OSError, SaveFailed) as error:
            self.error = str(error)
        if changed or old_error != self.error:
            self._notify_changed()  # an agent cannot extend the administrator's idle timer

    def _agent_admin(self) -> AgentReview | None:
        if (
            self._host.screen() == "agent"
            and self._host.elevated()
            and not self._is_locked()
            and not self._reset_needed
        ):
            return self.review
        return None

    @Slot()
    def toggleAgent(self) -> None:
        panel = self._agent_admin()
        if panel is None:
            return
        try:
            if panel.desk.epoch:
                self._reset_needed = True
                self.pollAgent()
                if not panel.desk.epoch:
                    later = " Cleanup is pending." if panel.desk.cleanup_pending else ""
                    self._host.emit(Good(f"Agent access is off.{later}"))
            else:
                panel.desk.enable()
                self._host.emit(Good("Agent access is on."))
        except (ValueError, OSError, SaveFailed) as error:
            self._host.emit(f"Could not change agent access: {error}")

    @Slot()
    def askAgentPictures(self) -> None:
        panel = self._agent_admin()
        if panel is None or not panel.desk.epoch:
            return
        try:
            panel.desk.ask()
            self._host.emit(Good(f"Asked for pictures for {len(panel.desk.requested)} products."))
        except (ValueError, OSError, SaveFailed) as error:
            self._host.emit(f"Could not request pictures: {error}")

    @Slot()
    def cancelAgentRequest(self) -> None:
        panel = self._agent_admin()
        if panel is None or not panel.desk.epoch or not panel.desk.request:
            return
        try:
            panel.desk.cancel_request()
            self._host.emit(Good("Cancelled the open picture request."))
        except (ValueError, OSError, SaveFailed) as error:
            self._host.emit(f"Could not cancel the picture request: {error}")

    @Slot(int)
    def turnAgent(self, step: int) -> None:
        panel = self._agent_admin()
        if panel is not None:
            panel.turn(step)
            self._host.emit()

    @Slot(str)
    def setSourceFilter(self, source: str) -> None:
        panel = self._agent_admin()
        if panel is not None:
            panel.set_source_filter(source)
            self._host.emit()

    @Slot(str, bool)
    def reviewAgentProposal(self, ticket: str, approve: bool) -> None:
        panel = self._agent_admin()
        if panel is not None and (item := panel.reviewed(ticket)) is not None:
            self._authorize_agent_decision([item], approve)

    @Slot()
    def approveAgentPictures(self) -> None:
        panel = self._agent_admin()
        if panel is not None:
            pictures = panel.valid_pictures()
            if pictures:
                self._authorize_agent_decision(pictures, True)

    def _authorize_agent_decision(self, items: list[Proposal], approve: bool) -> None:
        action = "Approve" if approve else "Reject"
        if len(items) == 1:
            item = items[0]
            if item.kind == "shop":
                target = "shop & receipt changes"
            else:
                product = self._products().get(item.product_key)
                name = product.display_name if product else str(item.fields.get("name", "unavailable product"))
                kind = {"picture": "picture for", "change": "changes to", "product": "new product"}[item.kind]
                target = f"{kind} {name}"
        else:
            target = f"{len(items)} picture proposals"
        self._host.ask_admin(
            "agent",
            f"{action} {target}.",
            act=lambda actor: self._decide_agent(items, approve, actor),
        )

    def _decide_agent(self, items: list[Proposal], approve: bool, actor: str) -> None:
        panel = self._agent_admin()
        if panel is None:
            return
        try:
            count, problems = panel.desk.decide(items, approve, actor, decode_picture)
        except (ValueError, OSError, SaveFailed) as error:
            self.pollAgent()
            self._host.emit(f"Could not finish the review: {error}")
            return
        self.pollAgent()
        action = "Approved" if approve else "Rejected"
        if problems:
            failed = len(items) - count or len(problems)
            self._host.emit(f"{action} {count}, {failed} failed. {problems[0]}")
        else:
            self._host.emit(Good(f"{action} {count} proposal(s)."))
