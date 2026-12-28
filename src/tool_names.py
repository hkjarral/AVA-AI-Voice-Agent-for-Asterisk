"""Provider aliases shared by registry lookup and configuration validation."""

# Tool name aliases for provider compatibility
# Different providers use different naming conventions for the same tools
TOOL_ALIASES = {
    "transfer": "blind_transfer",          # Legacy unified transfer name
    "transfer_call": "blind_transfer",     # ElevenLabs, some OpenAI prompts
    "hangup": "hangup_call",          # Alternative naming
    "end_call": "hangup_call",        # Alternative naming
    "transfer_to_queue": "blind_transfer",  # Legacy queue transfer
    "live_agent": "live_agent_transfer",  # Short alias used by some prompts
    "transfer_to_live_agent": "live_agent_transfer",
}
