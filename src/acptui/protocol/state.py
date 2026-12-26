"""Client-side model of a session, built from ``session/update`` notifications.

ACP v2 updates are upserts keyed by IDs (messages, tool calls, terminals, plans,
compactions) with patch semantics: an omitted field leaves the stored value
unchanged, ``None`` clears it. :class:`SessionState` applies them and reports what
changed, so a UI only has to render :class:`Change` events.
"""

import base64
import binascii
import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeIs

from aclientp.schema.v2 import (
    OVERLOADED,
    QUOTA_EXCEEDED,
    AgentMessage,
    AgentMessageChunk,
    AgentMessageCursorAnchor,
    AgentThought,
    AgentThoughtChunk,
    AgentThoughtCursorAnchor,
    AvailableCommandsUpdate,
    CompactionSummaryChunk,
    CompactionUpdate,
    ConfigOptionUpdate,
    CursorCompactionAnchor,
    CursorToolCallAnchor,
    CursorUpdate,
    IdleStateSessionUpdate,
    Notice,
    OtherStateSessionUpdate,
    PlanItems,
    PlanMarkdown,
    PlanRemoved,
    PlanUpdate,
    PromptSuggestionsUpdate,
    ReplayComplete,
    RequiresActionStateSessionUpdate,
    RunningStateSessionUpdate,
    SessionInfoUpdate,
    SessionMessage,
    SessionMessageChunk,
    SessionMessageCursorAnchor,
    SessionRewound,
    SubagentUpdate,
    Terminal,
    TerminalOutputChunk,
    TerminalUpdate,
    TextContent,
    TokenUsage,
    ToolCallContentChunk,
    ToolCallSessionUpdate,
    ToolCallUpdate,
    UnknownStateSessionUpdate,
    Usage as TurnUsage,
    UsageUpdate,
    UserMessage,
    UserMessageChunk,
    UserMessageCursorAnchor,
)
from aclientp.schema.v2.base import is_set

from acptui.protocol.quota import quota_error_detail


if TYPE_CHECKING:
    from collections.abc import Sequence

    from aclientp.schema.v2 import (
        AvailableCommand,
        BackgroundWork,
        ContentBlock,
        Cost,
        CumulativeUsage,
        CursorAnchor,
        Error,
        PromptDelivery,
        PromptSuggestion,
        SessionConfigOption,
        SessionUpdate,
        TerminalExitStatus,
        TerminalSize,
        ToolCallContent,
        ToolCallLocation,
    )

    from acptui.protocol.quota import QuotaState
    from acptui.shell import ShellCommand

MessageRole = Literal["user", "agent", "thought", "session"]
SessionActivity = Literal["idle", "running", "requires_action", "unknown"]

ANCHOR_ROLES: dict[str, MessageRole] = {
    "user_message": "user",
    "agent_message": "agent",
    "agent_thought": "thought",
    "session_message": "session",
}
"""The message role of each message cursor anchor type."""

OVERLOADED_TITLE = "The agent is overloaded: try again later"
"""Notice title of a ``-32004`` (Overloaded) error: temporary, the request may be retried."""

MAX_TERMINAL_BYTES = 512 * 1024
"""Terminal output kept per terminal; older bytes are dropped."""


def blocks_text(blocks: Sequence[ContentBlock]) -> str:
    """The text of content blocks; non-text blocks are left out."""
    return "".join(block.text for block in blocks if isinstance(block, TextContent))


def append_chunk(blocks: list[ContentBlock], block: ContentBlock) -> None:
    """Append a streamed chunk: plain text continues a plain text block before it.

    Agents stream a chunk per token or so; kept as blocks of their own, every redraw of
    a message walks all of them (quadratic in its length). Blocks with annotations or
    ``_meta`` stay separate (the audience decides what is shown).
    """
    last = blocks[-1] if blocks else None
    if _plain_text(block) and _plain_text(last):
        blocks[-1] = TextContent(text=last.text + block.text)
    else:
        blocks.append(block)


def _plain_text(block: ContentBlock | None) -> TypeIs[TextContent]:
    return isinstance(block, TextContent) and block.model_fields_set <= {"type", "text"}


# --- Timeline entries ---------------------------------------------------------------


@dataclass(eq=False)
class MessageEntry:
    """A user message, an agent message or an agent thought."""

    role: MessageRole
    message_id: str | None
    """``None`` for a user message not yet acknowledged by the agent."""

    blocks: list[ContentBlock] = field(default_factory=list)
    sender_session_id: str | None = None
    """For ``session`` messages: the sending session."""
    recipient_session_id: str | None = None
    """For ``session`` messages: the receiving session."""
    delivery: PromptDelivery | None = None
    """For a user message sent while the agent was working: ``steer`` or ``queue``."""
    rejected: bool = False
    """A rejected prompt stays in the timeline but no longer awaits an ID."""

    @property
    def text(self) -> str:
        """The message text."""
        return blocks_text(self.blocks)


@dataclass(eq=False)
class ToolCallEntry:
    """A tool call and its latest state."""

    tool_call_id: str
    name: str | None = None
    title: str | None = None
    kind: str | None = None
    status: str = "pending"
    content: list[ToolCallContent] = field(default_factory=list)
    locations: list[ToolCallLocation] = field(default_factory=list)
    raw_input: object = None
    raw_output: object = None
    can_cancel: bool = False

    @property
    def display_title(self) -> str:
        """Title for display, falling back to the tool name."""
        return self.title or self.name or self.tool_call_id

    @property
    def finished(self) -> bool:
        """Whether the tool call is done (successfully or not)."""
        return self.status in {"completed", "failed", "cancelled"}

    def apply(self, update: ToolCallUpdate) -> None:
        """Apply an upsert (patch semantics)."""
        if is_set(update.name):
            self.name = update.name
        if is_set(update.title):
            self.title = update.title
        if is_set(update.kind):
            self.kind = update.kind
        if is_set(update.status):
            self.status = update.status if update.status is not None else "pending"
        if is_set(update.content):
            self.content = list(update.content or ())
        if is_set(update.locations):
            self.locations = list(update.locations or ())
        if is_set(update.raw_input):
            self.raw_input = update.raw_input
        if is_set(update.raw_output):
            self.raw_output = update.raw_output
        if is_set(update.capabilities):
            caps = update.capabilities
            self.can_cancel = caps is not None and is_set(caps.cancel) and caps.cancel is not None


@dataclass(eq=False)
class PlanEntry:
    """A plan (structured items or markdown); updates replace its content."""

    plan_id: str
    content: PlanItems | PlanMarkdown
    removed: bool = False


@dataclass(eq=False)
class NoticeEntry:
    """Information for the user: an agent notice, or a turn that ended unusually."""

    severity: str
    title: str
    description: str | None = None


@dataclass(eq=False)
class CompactionEntry:
    """A context compaction."""

    compaction_id: str
    status: str
    summary: list[ContentBlock] = field(default_factory=list)
    error: str | None = None


@dataclass(eq=False)
class SubagentEntry:
    """A child session created by this session (a subagent)."""

    session_id: str
    title: str | None = None
    description: str | None = None
    activity: str = "idle"
    can_cancel: bool = False
    cwd: str | None = None
    additional_directories: list[str] = field(default_factory=list)

    @property
    def display_title(self) -> str:
        """Title for display."""
        return self.title or self.session_id


@dataclass(eq=False)
class ShellEntry:
    """A command the user ran in shell mode (local: the agent sees it with the next prompt)."""

    command: ShellCommand


Entry = (
    MessageEntry
    | ToolCallEntry
    | PlanEntry
    | NoticeEntry
    | CompactionEntry
    | SubagentEntry
    | ShellEntry
)
"""An item of the conversation timeline."""


@dataclass(eq=False)
class TerminalState:
    """An agent-owned terminal: display only, referenced by tool calls."""

    terminal_id: str
    command: str | None = None
    cwd: str | None = None
    output: bytearray = field(default_factory=bytearray)
    exit_status: TerminalExitStatus | None = None
    size: TerminalSize | None = None
    can_cancel: bool = False

    @property
    def exited(self) -> bool:
        """Whether the process has exited."""
        return self.exit_status is not None

    def append(self, data: bytes) -> None:
        """Append output, keeping at most :data:`MAX_TERMINAL_BYTES`."""
        self.output.extend(data)
        if len(self.output) > MAX_TERMINAL_BYTES:
            del self.output[: len(self.output) - MAX_TERMINAL_BYTES]


@dataclass(eq=False)
class CursorState:
    """A named position in the session's timeline (e.g. a point to fork from)."""

    cursor_id: str
    anchor: CursorAnchor | None = None
    can_fork: bool = False
    can_rewind: bool = False
    """Whether ``session/rewind`` takes this cursor now (the agent says so per cursor)."""


@dataclass(frozen=True)
class Usage:
    """Context window use and cost, as far as the agent reported them."""

    used: int | None = None
    size: int | None = None
    cost: Cost | None = None
    total: CumulativeUsage | None = None
    """The tokens the session used so far (``cumulativeUsage``): the agent's own total,
    which each report replaces. Not the sum of the turns seen here."""

    @property
    def fraction(self) -> float:
        """Used part of the context window (0..1)."""
        return self.used / self.size if self.used is not None and self.size else 0.0


_PART_COUNTS = (
    "input_tokens",
    "output_tokens",
    "thought_tokens",
    "cached_read_tokens",
    "cached_write_tokens",
)


def _terminal_blocks(entry: Entry) -> list[Terminal]:
    """The terminals a tool call shows (none for other entries)."""
    if not isinstance(entry, ToolCallEntry):
        return []
    return [block for block in entry.content if isinstance(block, Terminal)]


def add_usage(total: TurnUsage | None, usage: TurnUsage) -> TurnUsage:
    """Token counts added up (the model calls of a turn).

    Only ``total_tokens`` is always there: another count is in the sum when at least one
    side reports it, so it can be less than the truth when only some calls report it.
    """
    if total is None:
        return usage
    counts: dict[str, int] = {}
    for name in _PART_COUNTS:
        values = [v for v in (getattr(total, name), getattr(usage, name)) if isinstance(v, int)]
        if values:
            counts[name] = sum(values)
    return TurnUsage(total_tokens=total.total_tokens + usage.total_tokens, **counts)


# --- Changes ------------------------------------------------------------------------


@dataclass(frozen=True)
class EntryAdded:
    """A new timeline entry."""

    entry: Entry


@dataclass(frozen=True)
class EntryChanged:
    """A timeline entry changed.

    For messages, ``appended`` holds the text added by a chunk (so a UI can stream
    it); ``None`` means the content was replaced and must be rendered anew.
    """

    entry: Entry
    appended: str | None = None


@dataclass(frozen=True)
class EntriesRemoved:
    """Timeline entries are gone: the agent rewound the session."""

    entries: list[Entry]


@dataclass(frozen=True)
class TerminalChanged:
    """A terminal changed. ``appended`` is the new output, ``None`` for a replacement."""

    terminal: TerminalState
    appended: bytes | None = None


SessionField = Literal[
    "activity",
    "commands",
    "config",
    "usage",
    "title",
    "replay",
    "suggestions",
    "cursors",
    "pending",
]


@dataclass(frozen=True)
class SessionChanged:
    """A session-level property changed."""

    field: SessionField


Change = EntryAdded | EntryChanged | EntriesRemoved | TerminalChanged | SessionChanged
"""What an update changed."""


# --- The session ----------------------------------------------------------------------


def _decode(data: str) -> bytes:
    try:
        return base64.b64decode(data, validate=False)
    except binascii.Error, ValueError:
        return b""


@dataclass(eq=False)
class SessionState:
    """Everything the client knows about one session."""

    session_id: str
    cwd: str
    title: str | None = None
    entries: list[Entry] = field(default_factory=list)
    tool_calls: dict[str, ToolCallEntry] = field(default_factory=dict)
    terminals: dict[str, TerminalState] = field(default_factory=dict)
    plans: dict[str, PlanEntry] = field(default_factory=dict)
    commands: list[AvailableCommand] = field(default_factory=list)
    config_options: list[SessionConfigOption] = field(default_factory=list)
    usage: Usage | None = None
    activity: SessionActivity = "idle"
    stop_reason: str | None = None
    last_error: Error | None = None
    last_turn_usage: TurnUsage | None = None
    """What the last completed turn used: its ``token_usage`` updates added up, or the
    idle state's ``usage`` from an agent that does not send those."""
    background: list[BackgroundWork] = field(default_factory=list)
    suggestions: list[PromptSuggestion] = field(default_factory=list)
    cursors: dict[str, CursorState] = field(default_factory=dict)
    subagents: dict[str, SubagentEntry] = field(default_factory=dict)
    updated_at: str | None = None
    parent_id: str | None = None
    """For a subagent session: the session that owns it."""
    replaying: bool = False
    pending: list[MessageEntry] = field(default_factory=list)
    """User messages sent with a ``delivery`` the agent has not inserted yet, oldest first.

    They are not in :attr:`entries`: each joins the timeline where the agent inserts it.
    """
    quota: QuotaState | None = None
    """The connection's quota snapshot: names the limit of a ``-32003`` turn error."""
    _messages: dict[tuple[MessageRole, str], MessageEntry] = field(default_factory=dict)
    _compactions: dict[str, CompactionEntry] = field(default_factory=dict)
    _turn_usage: TurnUsage | None = None
    """The running turn's ``token_usage`` updates added up (``None``: none so far)."""

    @property
    def running(self) -> bool:
        """Whether the agent is working on a turn."""
        return self.activity in {"running", "requires_action"}

    # --- Forks --------------------------------------------------------------------

    def anchor_entry(self, cursor: CursorState) -> Entry | None:
        """The timeline entry ``cursor`` is anchored to (None: not one shown here)."""
        anchor = cursor.anchor
        match anchor:
            case CursorToolCallAnchor(tool_call_id=tool_call_id):
                return self.tool_calls.get(tool_call_id)
            case CursorCompactionAnchor(compaction_id=compaction_id):
                return self._compactions.get(compaction_id)
            case (
                UserMessageCursorAnchor()
                | AgentMessageCursorAnchor()
                | AgentThoughtCursorAnchor()
                | SessionMessageCursorAnchor()
            ):
                return self._messages.get((ANCHOR_ROLES[anchor.type], anchor.message_id))
            case _:
                return None

    def anchor_index(self, cursor: CursorState) -> int | None:
        """How many timeline entries come before ``cursor`` (None: it cannot be placed)."""
        entry = self.anchor_entry(cursor)
        position = getattr(cursor.anchor, "position", None)
        if entry is None or position not in {"before", "after"}:
            return None
        index = next((i for i, e in enumerate(self.entries) if e is entry), None)
        if index is None:
            return None
        return index if position == "before" else index + 1

    def forked(self, session_id: str, cursor: CursorState | None = None) -> SessionState:
        """A fork of this session: its timeline (up to ``cursor``), under ``session_id``.

        What the agent forked is its history; this is what the client shows of it. The
        entries are copies: the source session goes on independently.
        """
        cut = len(self.entries) if cursor is None else self.anchor_index(cursor)
        source = copy.deepcopy(self)
        entries = source.entries[: len(self.entries) if cut is None else cut]
        kept = {id(e) for e in entries}
        return SessionState(  # Untitled: the fork's title is the agent's to give
            session_id,
            self.cwd,
            entries=entries,
            tool_calls={k: v for k, v in source.tool_calls.items() if id(v) in kept},
            terminals=source.terminals,
            plans={k: v for k, v in source.plans.items() if id(v) in kept},
            commands=list(self.commands),
            config_options=list(self.config_options),
            usage=self.usage,
            subagents={k: v for k, v in source.subagents.items() if id(v) in kept},
            _messages={k: v for k, v in source._messages.items() if id(v) in kept},
            _compactions={k: v for k, v in source._compactions.items() if id(v) in kept},
        )

    # --- Local events -------------------------------------------------------------

    def add_local_user_message(self, blocks: Sequence[ContentBlock]) -> list[Change]:
        """Show a prompt the user just sent, before the agent acknowledges it."""
        entry = MessageEntry("user", None, list(blocks))
        self.entries.append(entry)
        return [EntryAdded(entry)]

    def add_pending_user_message(
        self, blocks: Sequence[ContentBlock], delivery: PromptDelivery
    ) -> tuple[MessageEntry, list[Change]]:
        """Hold a prompt sent with ``delivery`` until the agent inserts it."""
        entry = MessageEntry("user", None, list(blocks), delivery=delivery)
        self.pending.append(entry)
        return entry, [SessionChanged("pending")]

    def withdraw_pending(self, entry: MessageEntry) -> list[Change]:
        """Forget a pending message (withdrawn, or rejected by the agent)."""
        if entry not in self.pending:
            return []
        self.pending.remove(entry)
        return [SessionChanged("pending")]

    def acknowledge_user_message(self, entry: MessageEntry, message_id: str) -> list[Change]:
        """Record the ID the agent gave a local user message (``session/prompt`` result).

        A pending message joins the timeline here, unless its ``user_message`` came first.
        """
        if entry.message_id is not None:
            return []
        if ("user", message_id) in self._messages:  # Reported for another local message
            return self.withdraw_pending(entry)
        entry.message_id = message_id
        self._messages["user", message_id] = entry
        if entry not in self.pending:
            return []
        self.pending.remove(entry)
        self.entries.append(entry)
        return [EntryAdded(entry), SessionChanged("pending")]

    def add_shell_command(self, command: ShellCommand) -> list[Change]:
        """Show a command the user runs in shell mode."""
        entry = ShellEntry(command)
        self.entries.append(entry)
        return [EntryAdded(entry)]

    def add_notice(self, severity: str, title: str, description: str | None = None) -> list[Change]:
        """Add a client-side notice to the timeline."""
        entry = NoticeEntry(severity, title, description)
        self.entries.append(entry)
        return [EntryAdded(entry)]

    # --- Updates ------------------------------------------------------------------

    def apply(self, update: SessionUpdate) -> list[Change]:
        """Apply one ``session/update``; returns what changed."""
        pending = len(self.pending)
        changes = self._apply(update)
        if len(self.pending) != pending:
            changes.append(SessionChanged("pending"))
        return changes

    def _apply(self, update: SessionUpdate) -> list[Change]:  # noqa: PLR0911
        match update:
            case UserMessageChunk() | AgentMessageChunk() | AgentThoughtChunk():
                return self._message_chunk(update)
            case UserMessage() | AgentMessage() | AgentThought():
                return self._message_upsert(update)
            case ToolCallSessionUpdate():
                return self.apply_tool_call(update)
            case ToolCallContentChunk():
                return self._tool_call_chunk(update)
            case TerminalUpdate():
                return self._terminal_update(update)
            case TerminalOutputChunk():
                terminal = self._terminal(update.terminal_id)
                data = _decode(update.data)
                terminal.append(data)
                return [TerminalChanged(terminal, data)]
            case PlanUpdate():
                return self._plan_update(update.plan)
            case PlanRemoved():
                if (plan := self.plans.pop(update.plan_id, None)) is None:
                    return []
                plan.removed = True
                return [EntryChanged(plan)]
            case (
                RunningStateSessionUpdate()
                | IdleStateSessionUpdate()
                | RequiresActionStateSessionUpdate()
                | UnknownStateSessionUpdate()
                | OtherStateSessionUpdate()
            ):
                return self._state_update(update)
            case AvailableCommandsUpdate():
                self.commands = list(update.available_commands)
                return [SessionChanged("commands")]
            case ConfigOptionUpdate():
                self.config_options = list(update.config_options)
                return [SessionChanged("config")]
            case SessionInfoUpdate():
                if is_set(update.updated_at):
                    self.updated_at = update.updated_at
                if not is_set(update.title):
                    return []
                self.title = update.title
                return [SessionChanged("title")]
            case UsageUpdate():
                # A patch: an omitted field keeps the last value, None clears it.
                last = self.usage or Usage()
                self.usage = Usage(
                    update.used if is_set(update.used) else last.used,
                    update.size if is_set(update.size) else last.size,
                    update.cost if is_set(update.cost) else last.cost,
                    update.cumulative_usage if is_set(update.cumulative_usage) else last.total,
                )
                return [SessionChanged("usage")]
            case SessionRewound():
                return self._rewound(update)
            case TokenUsage():
                # One model call (or run) of the turn. Only while the agent works: these
                # are never replayed, and one sent between turns belongs to no turn.
                if self.activity != "idle":
                    self._turn_usage = add_usage(self._turn_usage, update.usage)
                return []
            case Notice():
                description = update.description if is_set(update.description) else None
                return self.add_notice(update.severity, update.title, description)
            case CompactionUpdate():
                return self._compaction_update(update)
            case CompactionSummaryChunk():
                compaction, changes = self._compaction(update.compaction_id)
                append_chunk(compaction.summary, update.content)
                return [*changes, EntryChanged(compaction)]
            case ReplayComplete():
                self.replaying = False
                return [SessionChanged("replay")]
            case PromptSuggestionsUpdate():
                self.suggestions = list(update.suggestions)
                return [SessionChanged("suggestions")]
            case CursorUpdate():
                return self._cursor_update(update)
            case SubagentUpdate():
                return self._subagent_update(update)
            case SessionMessage():
                return self._session_message(update)
            case SessionMessageChunk():
                entry, created = self._message_entry("session", update.message_id)
                append_chunk(entry.blocks, update.content)
                text = update.content.text if isinstance(update.content, TextContent) else None
                return [EntryAdded(entry) if created else EntryChanged(entry, appended=text)]
            case _:
                # Custom (``_``-prefixed) or future update kinds: nothing to show.
                return []

    def _cursor_update(self, update: CursorUpdate) -> list[Change]:
        cursor = self.cursors.get(update.cursor_id)
        if cursor is None:
            cursor = self.cursors[update.cursor_id] = CursorState(update.cursor_id)
        if is_set(update.anchor) and update.anchor is not None and cursor.anchor is None:
            cursor.anchor = update.anchor  # fixed after the first update
        if is_set(update.capabilities):
            caps = update.capabilities
            cursor.can_fork = caps is not None and is_set(caps.fork) and caps.fork is not None
            cursor.can_rewind = caps is not None and is_set(caps.rewind) and caps.rewind is not None
        return [SessionChanged("cursors")]

    def _rewound(self, update: SessionRewound) -> list[Change]:
        """The agent rewound the session: what came after the cursor is not part of it.

        Removed are the messages, thoughts, tool calls, compactions, notices and shell
        commands after the cursor's position, the terminals shown only through a removed
        tool call, and the cursors that pointed there (with the one named). Plans and
        subagents are not history: they stay, as do the title, the options and usage.
        """
        cursor = self.cursors.pop(update.cursor_id, None)
        cut = self.anchor_index(cursor) if cursor is not None else None
        if cut is None:
            detail = "It is not known where to: what is shown may contain removed history."
            return [
                *self.add_notice("warning", "The agent rewound the session", detail),
                SessionChanged("cursors"),
            ]
        kept = PlanEntry | SubagentEntry
        removed: list[Entry] = [e for e in self.entries[cut:] if not isinstance(e, kept)]
        gone = {id(entry) for entry in removed}
        for other in list(self.cursors.values()):
            if id(self.anchor_entry(other)) in gone:
                del self.cursors[other.cursor_id]
        self.entries = [entry for entry in self.entries if id(entry) not in gone]
        self.tool_calls = {k: v for k, v in self.tool_calls.items() if id(v) not in gone}
        self._messages = {k: v for k, v in self._messages.items() if id(v) not in gone}
        self._compactions = {k: v for k, v in self._compactions.items() if id(v) not in gone}
        shown = {block.terminal_id for call in removed for block in _terminal_blocks(call)}
        shown -= {
            b.terminal_id for call in self.tool_calls.values() for b in _terminal_blocks(call)
        }
        shown -= {getattr(work, "terminal_id", None) for work in self.background}
        for terminal_id in shown:
            self.terminals.pop(terminal_id, None)
        return [EntriesRemoved(removed), SessionChanged("cursors")]

    def _subagent_update(self, update: SubagentUpdate) -> list[Change]:
        entry = self.subagents.get(update.session_id)
        created = entry is None
        if entry is None:
            entry = self.subagents[update.session_id] = SubagentEntry(update.session_id)
            self.entries.append(entry)
        if is_set(update.title):
            entry.title = update.title
        if is_set(update.description):
            entry.description = update.description
        if is_set(update.cwd):
            entry.cwd = update.cwd
        if is_set(update.additional_directories):
            entry.additional_directories = list(update.additional_directories or ())
        if is_set(update.capabilities):
            caps = update.capabilities
            entry.can_cancel = caps is not None and is_set(caps.cancel) and caps.cancel is not None
        if is_set(update.state):
            entry.activity = update.state.state if update.state is not None else "unknown"
        return [EntryAdded(entry) if created else EntryChanged(entry)]

    def _session_message(self, update: SessionMessage) -> list[Change]:
        entry, created = self._message_entry("session", update.message_id)
        if is_set(update.sender_session_id):
            entry.sender_session_id = update.sender_session_id
        if is_set(update.recipient_session_id):
            entry.recipient_session_id = update.recipient_session_id
        if is_set(update.content):
            entry.blocks = list(update.content or ())
        return [EntryAdded(entry) if created else EntryChanged(entry)]

    def set_config_options(self, options: Sequence[SessionConfigOption]) -> list[Change]:
        """Replace the config options (e.g. from a ``session/set_config_option`` result)."""
        self.config_options = list(options)
        return [SessionChanged("config")]

    def set_commands(self, commands: Sequence[AvailableCommand]) -> list[Change]:
        """Replace the available commands (e.g. from a ``session/new`` result)."""
        self.commands = list(commands)
        return [SessionChanged("commands")]

    def _message_entry(
        self, role: MessageRole, message_id: str, text: str = ""
    ) -> tuple[MessageEntry, bool]:
        """The message with this ID, creating it if needed; also whether it is new.

        A user message the agent reports first (before ``session/prompt`` returned)
        adopts a local user message still waiting for its ID: the first whose text starts
        with ``text`` (the reported text so far), else the oldest one in the timeline. A
        pending (steer / queue) message is only adopted by its text, since the agent may
        insert those in another order; it then joins the timeline (reported as new).
        """
        if (entry := self._messages.get((role, message_id))) is not None:
            return entry, False
        if role == "user" and not self.replaying:
            local = [
                e
                for e in self.entries
                if isinstance(e, MessageEntry)
                and e.role == "user"
                and e.message_id is None
                and not e.rejected
            ]
            candidates = [*local, *sorted(self.pending, key=lambda e: e.delivery != "steer")]
            adopted = next((e for e in candidates if e.text.startswith(text)), None)
            if adopted is None and local:
                adopted = local[0]
            if adopted is not None:
                adopted.message_id = message_id
                adopted.blocks.clear()
                self._messages[role, message_id] = adopted
                if adopted not in self.pending:
                    return adopted, False
                self.pending.remove(adopted)
                self.entries.append(adopted)
                return adopted, True
        entry = MessageEntry(role, message_id)
        self._messages[role, message_id] = entry
        self.entries.append(entry)
        return entry, True

    def _message_chunk(
        self, update: UserMessageChunk | AgentMessageChunk | AgentThoughtChunk
    ) -> list[Change]:
        role: MessageRole = (
            "user"
            if isinstance(update, UserMessageChunk)
            else "agent"
            if isinstance(update, AgentMessageChunk)
            else "thought"
        )
        text = update.content.text if isinstance(update.content, TextContent) else ""
        entry, created = self._message_entry(role, update.message_id, text)
        replaced = not created and role == "user" and not entry.blocks
        append_chunk(entry.blocks, update.content)
        if created:
            return [EntryAdded(entry)]
        if replaced or not isinstance(update.content, TextContent):
            return [EntryChanged(entry)]
        return [EntryChanged(entry, appended=update.content.text)]

    def _message_upsert(self, update: UserMessage | AgentMessage | AgentThought) -> list[Change]:
        role: MessageRole = (
            "user"
            if isinstance(update, UserMessage)
            else "agent"
            if isinstance(update, AgentMessage)
            else "thought"
        )
        content = update.content if is_set(update.content) else None
        entry, created = self._message_entry(role, update.message_id, blocks_text(content or ()))
        if is_set(update.content):
            entry.blocks = list(update.content or ())
        return [EntryAdded(entry) if created else EntryChanged(entry)]

    def apply_tool_call(self, update: ToolCallUpdate) -> list[Change]:
        """Apply a tool call upsert (also used for tool calls in permission requests)."""
        entry = self.tool_calls.get(update.tool_call_id)
        if entry is None:
            entry = ToolCallEntry(update.tool_call_id)
            entry.apply(update)
            self.tool_calls[update.tool_call_id] = entry
            self.entries.append(entry)
            return [EntryAdded(entry)]
        entry.apply(update)
        return [EntryChanged(entry)]

    def _tool_call_chunk(self, update: ToolCallContentChunk) -> list[Change]:
        entry = self.tool_calls.get(update.tool_call_id)
        if entry is None:
            entry = ToolCallEntry(update.tool_call_id, content=[update.content])
            self.tool_calls[update.tool_call_id] = entry
            self.entries.append(entry)
            return [EntryAdded(entry)]
        entry.content.append(update.content)
        return [EntryChanged(entry)]

    def _terminal(self, terminal_id: str) -> TerminalState:
        if (terminal := self.terminals.get(terminal_id)) is None:
            terminal = self.terminals[terminal_id] = TerminalState(terminal_id)
        return terminal

    def _terminal_update(self, update: TerminalUpdate) -> list[Change]:
        terminal = self._terminal(update.terminal_id)
        if is_set(update.command):
            terminal.command = update.command
        if is_set(update.cwd):
            terminal.cwd = update.cwd
        if is_set(update.output):
            terminal.output = bytearray()
            if update.output is not None:
                terminal.append(_decode(update.output.data))
        if is_set(update.exit_status):
            terminal.exit_status = update.exit_status
        if is_set(update.size):
            terminal.size = update.size
        if is_set(update.capabilities):
            caps = update.capabilities
            terminal.can_cancel = (
                caps is not None and is_set(caps.cancel) and caps.cancel is not None
            )
        return [TerminalChanged(terminal)]

    def _plan_update(self, content: PlanItems | PlanMarkdown | object) -> list[Change]:
        if not isinstance(content, PlanItems | PlanMarkdown):
            return []
        plan = self.plans.get(content.plan_id)
        if plan is None:
            plan = self.plans[content.plan_id] = PlanEntry(content.plan_id, content)
            self.entries.append(plan)
            return [EntryAdded(plan)]
        plan.content = content
        return [EntryChanged(plan)]

    def _state_update(
        self,
        update: RunningStateSessionUpdate
        | IdleStateSessionUpdate
        | RequiresActionStateSessionUpdate
        | UnknownStateSessionUpdate
        | OtherStateSessionUpdate,
    ) -> list[Change]:
        changes: list[Change] = []
        if is_set(update.background):
            self.background = list(update.background or ())
        match update:
            case RunningStateSessionUpdate():
                self.activity = "running"
                self.stop_reason = None
                self.last_error = None
            case RequiresActionStateSessionUpdate():
                self.activity = "requires_action"
            case UnknownStateSessionUpdate() | OtherStateSessionUpdate():
                self.activity = "unknown"
            case IdleStateSessionUpdate():
                self.activity = "idle"
                stop = update.stop_reason if is_set(update.stop_reason) else None
                self.stop_reason = stop
                error = update.error if is_set(update.error) else None
                self.last_error = error
                # The turn's token_usage updates are its usage. The idle state's `usage`
                # (removed from ACP, still sent by agents in transition) counts the same
                # tokens again, so it is only the fallback.
                turn_usage, self._turn_usage = self._turn_usage, None
                if turn_usage is None and is_set(update.usage):
                    turn_usage = update.usage
                if turn_usage is not None:
                    self.last_turn_usage = turn_usage
                if error is not None and error.code == QUOTA_EXCEEDED:
                    detail = quota_error_detail(error.message, error.data, self.quota)
                    changes += self.add_notice("error", "Quota exceeded", detail)
                elif error is not None and error.code == OVERLOADED:
                    changes += self.add_notice("warning", OVERLOADED_TITLE, error.message)
                elif stop == "error" or error is not None:
                    detail = error.message if error is not None else None
                    changes += self.add_notice("error", "The turn failed", detail)
                elif stop == "cancelled":
                    changes += self.add_notice("warning", "Cancelled")
                elif stop == "refusal":
                    changes += self.add_notice("warning", "The agent refused to continue")
                elif stop in {"max_tokens", "max_turn_requests"}:
                    changes += self.add_notice("warning", f"Turn stopped: {stop.replace('_', ' ')}")
        return [SessionChanged("activity"), *changes]

    def _compaction(self, compaction_id: str) -> tuple[CompactionEntry, list[Change]]:
        if (entry := self._compactions.get(compaction_id)) is not None:
            return entry, []
        entry = self._compactions[compaction_id] = CompactionEntry(compaction_id, "in_progress")
        self.entries.append(entry)
        return entry, [EntryAdded(entry)]

    def _compaction_update(self, update: CompactionUpdate) -> list[Change]:
        entry, changes = self._compaction(update.compaction_id)
        if is_set(update.status):
            entry.status = update.status if update.status is not None else "in_progress"
        if is_set(update.summary):
            entry.summary = list(update.summary or ())
        if is_set(update.error):
            entry.error = update.error
        return changes or [EntryChanged(entry)]
