"""Kokila Voice (India): Kokila's own calling engine.

Plivo (India data region) carries the phone call and streams its audio to the `voice` service over a WebSocket.
Pipecat runs the conversation there with Sarvam speech-to-text, an LLM and Sarvam text-to-speech. Call events
and tool calls go through the same signed pipeline as other providers, so billing, consent, leads and analytics
behave identically.
"""
