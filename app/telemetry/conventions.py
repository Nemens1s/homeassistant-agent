# Single source of truth for OTel span names and attribute keys.
# Span names follow the design doc's "Telemetry span model" section.
# Attribute names follow OTel GenAI semantic conventions where one exists
# (experimental — pinned here); project-specific attributes use the "gosling." prefix.
# No OTel import needed: these are plain string constants.

# ---------------------------------------------------------------------------
# Span names
# ---------------------------------------------------------------------------

# Root span for a request (created in main.py and the CLI)
SPAN_INVOKE_AGENT = "invoke_agent gosling"

# One per model step (LLM or fast-path synthetic response)
SPAN_CHAT = "chat"

# Child of the first-step chat span; created by FastPathMiddleware
SPAN_CLASSIFY = "fast_path.classify"

# One per tool execution (created by TelemetryMiddleware)
SPAN_EXECUTE_TOOL = "execute_tool"

# One per lang-mt hop (created by the language adapter at the HTTP edge)
SPAN_LANG_INBOUND = "lang.inbound"
SPAN_LANG_OUTBOUND = "lang.outbound"

# ---------------------------------------------------------------------------
# OTel GenAI semantic convention attribute keys
# (experimental spec, pinned to the names current at design time)
# ---------------------------------------------------------------------------

# invoke_agent gosling + chat spans
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"

# execute_tool spans
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"

# ---------------------------------------------------------------------------
# gosling.* project-specific attribute keys
# ---------------------------------------------------------------------------

# --- invoke_agent gosling span ---

# Channel through which the request arrived: ui | assist | cli | event
GOSLING_CHANNEL = "gosling.channel"

# HTTP endpoint or "cli"
GOSLING_ENDPOINT = "gosling.endpoint"

# Optional device_id forwarded by the Assist component
GOSLING_DEVICE_ID = "gosling.device_id"

# Request context forwarded by the Assist component, and what it resolved to:
# the satellite entity, the device's area_id, the speaker's person entity_id
GOSLING_SATELLITE_ID = "gosling.context.satellite_id"
GOSLING_CONTEXT_AREA = "gosling.context.area"
GOSLING_CONTEXT_PERSON = "gosling.context.person"

GOSLING_CONTEXT_DURATION_MS = "gosling.context.duration_ms"
GOSLING_CONTEXT_STATUS = "gosling.context.status"

# Configured LLM provider (e.g. "llamacpp", "openai"); paired with gen_ai.request.model
GOSLING_LLM_PROVIDER = "gosling.llm.provider"

# User message as received (post-Whisper for voice)
GOSLING_INPUT_TEXT = "gosling.input.text"

# Final reply text
GOSLING_OUTPUT_TEXT = "gosling.output.text"

# hassil | fast_path | action_match | prefetch | agent — which tier answered the first step
GOSLING_PATH = "gosling.path"

# Model name of the strict action matcher's synthetic responses; how
# model_calls rows tell an action-match hit from a fast-path hit
ACTION_MATCH_MODEL = "action_match"

# Model name of the pre-fetch tier's synthetic read calls (same role)
PREFETCH_MODEL = "prefetch"

# Model name of the HassIL tier's synthetic action calls (same role)
HASSIL_MODEL = "hassil"

# The HassIL intent that matched, and the language of the template it matched in
GOSLING_HASSIL_INTENT = "gosling.hassil.intent"
GOSLING_HASSIL_LANGUAGE = "gosling.hassil.language"

# tool_call id prefixes of the synthetic tiers' calls; tool_offer_stats
# excludes them from what the model "chose"
FASTPATH_PREFIX = "fastpath-"
ACTION_MATCH_PREFIX = "actionmatch-"
PREFETCH_PREFIX = "prefetch-"
HASSIL_PREFIX = "hassil-"

# ok | recursion_limit | error | cancelled
GOSLING_OUTCOME = "gosling.outcome"

# SHA-256 (16 hex chars) of the base system prompt (see Snapshots)
GOSLING_PROMPT_HASH = "gosling.prompt_hash"

# SHA-256 (16 hex chars) of the full tool registry schema at build time
GOSLING_TOOLSET_HASH = "gosling.toolset_hash"

# Maximum tool tier allowed for this request
GOSLING_MAX_TIER = "gosling.max_tier"

# App version string
GOSLING_APP_VERSION = "gosling.app_version"

# Time to first token in ms (streaming endpoint only)
GOSLING_TTFT_MS = "gosling.ttft_ms"

# --- chat span ---

# True for synthetic fast-path responses
GOSLING_FAST_PATH = "gosling.fast_path"

# True when the reply after an agent-path trigger_action was templated (no LLM)
GOSLING_TEMPLATED_REPLY = "gosling.templated_reply"

# 1-based step index within the request
GOSLING_STEP = "gosling.step"

# JSON list of tool names in request.tools (after subsetting)
GOSLING_TOOLS_OFFERED = "gosling.tools.offered"

# Number of messages sent to the model after trimming
GOSLING_MESSAGES_COUNT = "gosling.messages.count"

# Full thinking text (reasoning field or <think> block)
GOSLING_THINKING_TEXT = "gosling.thinking.text"

# Visible content text
GOSLING_CONTENT_TEXT = "gosling.content.text"

# JSON list of {id, name, args}
GOSLING_TOOL_CALLS = "gosling.tool_calls"

# --- fast_path.classify span ---

# Backend name (e.g. "needle", "needle-remote", or "action_match")
GOSLING_FP_BACKEND = "gosling.fast_path.backend"

# SHA-256 (16 hex chars) of the menu items as sent to the backend
GOSLING_FP_MENU_HASH = "gosling.fast_path.menu_hash"

# Predicted entity_id, or empty string for a miss
GOSLING_FP_ENTITY_ID = "gosling.fast_path.entity_id"

# Model confidence score
GOSLING_FP_CONFIDENCE = "gosling.fast_path.confidence"

# Acceptance threshold configured for the backend
GOSLING_FP_THRESHOLD = "gosling.fast_path.threshold"

# True when confidence >= threshold and entity_id is set
GOSLING_FP_ACCEPTED = "gosling.fast_path.accepted"

# Reason not classified: disabled | empty_menu | error
GOSLING_FP_SKIP_REASON = "gosling.fast_path.skip_reason"

# overridden | kept | unsupported — the request's area vs the classifier's
# `room` argument; set only when the correction step ran
GOSLING_FP_ROOM_OVERRIDE = "gosling.fast_path.room_override"

# --- pre-fetch (set on the first-step chat span; OTLP export only, the
# SQLite store keeps the path via model_calls.model = PREFETCH_MODEL) ---

# The read tool run before the first model call
GOSLING_PREFETCH_TOOL = "gosling.prefetch.tool"

# Which rule chose it: entity_id | room | keyword
GOSLING_PREFETCH_RULE = "gosling.prefetch.rule"

# --- execute_tool span ---

# Tool input arguments as JSON with sorted keys
GOSLING_TOOL_ARGS = "gosling.tool.args"

# Status parsed from the result envelope (ok, error, repeated_call, etc.)
GOSLING_TOOL_STATUS = "gosling.tool.status"

# Error code parsed from the result envelope (AI-gate codes, repeated_call, etc.)
GOSLING_TOOL_ERROR_CODE = "gosling.tool.error_code"

# Full result envelope JSON, capped at 64 KB
GOSLING_TOOL_RESULT = "gosling.tool.result"


# --- language layer (invoke_agent gosling span) ---

# True when the language adapter is active for this request
GOSLING_LANG_ENABLED = "gosling.lang.enabled"

# Language the message was treated as: an ISO code from settings.languages
GOSLING_LANG_DETECTED = "gosling.lang.detected"

# Detector confidence for that language
GOSLING_LANG_CONFIDENCE = "gosling.lang.confidence"

# How the language was decided: local | detector | thread_prior | person_prior | default
GOSLING_LANG_SOURCE = "gosling.lang.source"

# The user's message before translation (gosling.input.text holds the English)
GOSLING_LANG_ORIGINAL_TEXT = "gosling.lang.original_text"

# The reply as sent to the user (gosling.output.text holds the English)
GOSLING_LANG_REPLY_NATIVE = "gosling.lang.reply_native"

# JSON list of glossary entry ids matched in the request
GOSLING_LANG_GLOSSARY_HITS = "gosling.lang.glossary_hits"

# Failure code from lang-mt: mt_timeout | mt_unavailable | mt_placeholder_lost | mt_error
GOSLING_LANG_ERROR = "gosling.lang.error"
