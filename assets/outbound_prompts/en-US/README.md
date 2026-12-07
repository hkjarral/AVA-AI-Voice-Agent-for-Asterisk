# Outbound Prompt Assets (en-US)

This folder contains **small, versioned telephony prompt assets** shipped with Asterisk AI Voice Agent for the outbound campaign dialer.

## Files

- `aava-consent-default.ulaw`
  - Default consent prompt (DTMF 1 accept / 2 deny).
- `aava-voicemail-default.ulaw`
  - Default voicemail drop message.

These are **8kHz μ-law (G.711 ulaw)** raw audio files intended to be placed in the runtime media directory:

- Host path: `./asterisk_media/ai-generated/`
- Container path: `/mnt/asterisk_media/ai-generated/`
- Asterisk sounds path (symlink): `/var/lib/asterisk/sounds/ai-generated/`

Media URIs used by Asterisk:

- `sound:ai-generated/aava-consent-default`
- `sound:ai-generated/aava-voicemail-default`

## Licensing

These prompt assets are provided under this repository’s license (same as the codebase).

## Call AVA authentication prompts

`aava-phone-enter.ulaw` says “Enter your six digit PIN, followed by pound.”
`aava-phone-refused.ulaw` says “Access unavailable. Goodbye.”
Both recordings were synthesized offline with the eSpeak NG 1.52 English US formant voice at 152 words per minute and converted to mono 8 kHz G.711 µ-law. They are static, contain no caller information, and install through the same media copy as the outbound prompts. Asterisk serves them from `sound:ai-generated/` before any model connection.
