"""The `voice` service: Plivo's media stream in, a Pipecat conversation (Sarvam STT -> LLM -> Sarvam TTS) out.

Run with: uvicorn app.voice_engine.runtime:app --host 0.0.0.0 --port 8010
Needs the optional `voice` dependencies (pip install -e ".[voice]").
"""

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

from fastapi import FastAPI, WebSocket
from fastapi.concurrency import run_in_threadpool
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import EndFrame, EndWorkerFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.serializers.plivo import PlivoFrameSerializer
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.base_llm import BaseOpenAILLMService
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams, FastAPIWebsocketTransport
from pipecat.workers.runner import WorkerRunner

from app.core.config import get_settings
from app.voice.base import ProviderError
from app.voice_engine import events, plivo, session, state

log = logging.getLogger("kokila.voice_engine")
app = FastAPI(title="Kokila Voice", docs_url=None, redoc_url=None, openapi_url=None)

SPOKEN = (
    "\n\nYou are speaking on a phone call. Reply in short, natural spoken sentences. "
    "Never use lists, markdown, emojis or symbols. Speak numbers and times the way people say them."
)


@app.get("/health")
def health() -> dict:
    missing = get_settings().voice_engine_missing()
    return {"status": "ok" if not missing else "not_configured", "missing": missing}


def build_llm(system_instruction: str) -> BaseOpenAILLMService:
    s = get_settings()
    kind, model = session.llm_choice()
    if kind == "openai":
        from pipecat.services.openai.llm import OpenAILLMService

        return OpenAILLMService(api_key=s.openai_api_key, settings=OpenAILLMService.Settings(model=model, system_instruction=system_instruction))
    from pipecat.services.sarvam.llm import SarvamLLMService

    return SarvamLLMService(api_key=s.sarvam_api_key, settings=SarvamLLMService.Settings(model=model, system_instruction=system_instruction))


def _language(locale: str) -> Language | str:
    return Language(locale) if locale != "unknown" else "unknown"


async def read_start(websocket: WebSocket, max_messages: int = 5) -> dict[str, str]:
    """Plivo's first stream message is `start` with streamId and callId."""
    for _ in range(max_messages):
        msg = json.loads(await websocket.receive_text())
        if msg.get("event") == "start":
            start = msg.get("start") or {}
            return {"stream_id": str(start.get("streamId") or ""), "call_id": str(start.get("callId") or "")}
    raise ValueError("no start event from Plivo")


class CallRun:
    """One live call: pipeline, tool handlers, and the events Kokila needs afterwards."""

    def __init__(self, call_id: str, ctx: dict[str, Any], sess: session.EngineSession):
        self.call_id, self.ctx, self.sess = call_id, ctx, sess
        self.started = time.time()
        self.end_reason = "user_hangup"
        self.context: LLMContext | None = None
        self.worker: PipelineWorker | None = None

    # ---- tools -----------------------------------------------------------------------------------------------
    def tools(self) -> list[tuple[FunctionSchema, Any]]:
        out = []
        for t in session.function_tools(self.sess.spec):
            if t["kind"] == "end_call":
                handler = self._end_call
            elif t["kind"] == "transfer_call":
                handler = self._transfer
            else:
                handler = self._custom(t["name"])
            out.append((FunctionSchema(name=t["name"], description=t["description"], properties=t["properties"], required=t["required"]), handler))
        return out

    def _custom(self, name: str):
        async def handler(params: FunctionCallParams) -> None:
            result = await run_in_threadpool(events.run_tool, self.call_id, self.ctx, name, dict(params.arguments or {}))
            await params.result_callback(result)

        return handler

    async def _end_call(self, params: FunctionCallParams) -> None:
        self.end_reason = "agent_hangup"
        await params.result_callback({"status": "ending"})
        await params.llm.push_frame(EndWorkerFrame())  # flushes the goodbye, then the serializer hangs up

    async def _transfer(self, params: FunctionCallParams) -> None:
        number, plivo_uuid = self.sess.transfer_number, self.ctx.get("plivo_call_uuid")
        if not (number and plivo_uuid):
            await params.result_callback({"status": "error", "message": "Transfer is not available. Offer a callback instead."})
            return
        self.end_reason = "call_transfer"
        state.update(self.call_id, transfer_to=number)
        await params.result_callback({"status": "transferring"})
        await asyncio.sleep(2.5)  # let the agent finish "connecting you now"
        s = get_settings()
        url = s.public_base_url.rstrip("/") + f"/api/v1/voice-engine/plivo/transfer?cid={self.call_id}"
        try:
            await run_in_threadpool(plivo.PlivoClient(s.plivo_auth_id, s.plivo_auth_token, s.plivo_api_base).transfer, plivo_uuid, url)
        except ProviderError as exc:
            log.warning("transfer failed for %s: %s", self.call_id, exc)
            self.end_reason = "user_hangup"

    # ---- pipeline --------------------------------------------------------------------------------------------
    def build(self, websocket: WebSocket, stream: dict[str, str]) -> tuple[FastAPIWebsocketTransport, PipelineWorker]:
        """Create the call's transport and pipeline (no network until the worker runs)."""
        s = get_settings()
        lang = _language(self.sess.locale)
        transport = FastAPIWebsocketTransport(
            websocket=websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                add_wav_header=False,
                serializer=PlivoFrameSerializer(stream["stream_id"], stream["call_id"], s.plivo_auth_id, s.plivo_auth_token),
            ),
        )
        stt = SarvamSTTService(api_key=s.sarvam_api_key, settings=SarvamSTTService.Settings(language=lang))
        tts = SarvamTTSService(
            api_key=s.sarvam_api_key,
            settings=SarvamTTSService.Settings(model=s.voice_engine_tts_model, voice=self.sess.speaker, language=lang if lang != "unknown" else Language.EN_IN),
        )
        llm = build_llm(self.sess.prompt + SPOKEN)
        tools = self.tools()
        for schema, handler in tools:
            llm.register_function(schema.name, handler)
        self.context = LLMContext(tools=ToolsSchema(standard_tools=[schema for schema, _ in tools])) if tools else LLMContext()
        user_agg, assistant_agg = LLMContextAggregatorPair(self.context, user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()))
        pipeline = Pipeline([transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg])
        self.worker = PipelineWorker(pipeline, params=PipelineParams(audio_in_sample_rate=8000, audio_out_sample_rate=8000))
        return transport, self.worker

    async def run(self, websocket: WebSocket, stream: dict[str, str]) -> None:
        transport, worker = self.build(websocket, stream)
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)

        @transport.event_handler("on_client_connected")
        async def _connected(_transport, _client):
            if self.sess.greeting:
                await worker.queue_frames([TTSSpeakFrame(self.sess.greeting)])

        @transport.event_handler("on_client_disconnected")
        async def _disconnected(_transport, _client):
            await runner.cancel()

        limit = asyncio.create_task(self._limit_duration())
        try:
            await runner.run()
        finally:
            limit.cancel()

    async def _limit_duration(self) -> None:
        await asyncio.sleep(max(30, self.sess.spec.max_call_seconds))
        self.end_reason = "max_duration_reached"
        if self.worker is not None:
            await self.worker.queue_frames([TTSSpeakFrame("We have reached the time limit for this call. Thank you, goodbye."), EndFrame()])

    # ---- events ----------------------------------------------------------------------------------------------
    def _times(self) -> dict[str, int]:
        start, end = int(self.started * 1000), int(time.time() * 1000)
        return {"start_timestamp": start, "end_timestamp": end, "duration_ms": end - start}

    async def finish(self) -> None:
        messages = self.context.get_messages() if self.context is not None else []
        text, segments = session.transcript(messages)
        common = {"transcript": text, "transcript_object": segments, **self._times()}
        if state.mark_once(self.call_id, "ended"):
            await run_in_threadpool(events.emit, self.call_id, self.ctx, "call_ended", call_status="ended", disconnection_reason=self.end_reason, **common)
        analysis = await self._analyse(text)
        await run_in_threadpool(events.emit, self.call_id, self.ctx, "call_analyzed", call_status="ended", call_analysis=analysis, **common)

    async def _analyse(self, text: str) -> dict:
        if not text:
            return session.parse_analysis(None, self.sess.spec)
        try:
            llm = build_llm(session.analysis_instruction(self.sess.spec))
            raw = await llm.run_inference(LLMContext(messages=[{"role": "user", "content": text}]), max_tokens=800)
        except Exception:  # noqa: BLE001 - analysis is best effort; the call itself is already recorded
            log.exception("post-call analysis failed for %s", self.call_id)
            raw = None
        return session.parse_analysis(raw, self.sess.spec)


@app.websocket("/ws/{call_id}")
async def media_stream(websocket: WebSocket, call_id: str, t: str | None = None) -> None:
    if not state.valid_stream_token(call_id, t):
        await websocket.close(code=4401)
        return
    ctx = await run_in_threadpool(state.load, call_id)
    sess = await run_in_threadpool(session.load_session, ctx) if ctx else None
    if ctx is None or sess is None:
        await websocket.close(code=4404)
        return
    await websocket.accept()
    try:
        stream = await read_start(websocket)
    except (ValueError, json.JSONDecodeError):
        await websocket.close(code=4400)
        return
    ctx = await run_in_threadpool(state.update, call_id, connected=True, plivo_call_uuid=ctx.get("plivo_call_uuid") or stream["call_id"]) or ctx
    run = CallRun(call_id, ctx, sess)
    await run_in_threadpool(events.emit, call_id, ctx, "call_started", call_status="ongoing", start_timestamp=int(run.started * 1000))
    try:
        await run.run(websocket, stream)
    except Exception:  # noqa: BLE001 - a broken call must still be recorded
        log.exception("call %s crashed", call_id)
        run.end_reason = "error_kokila_voice"
    finally:
        # Record the call in its own task: if this connection is being cancelled (shutdown, client gone), the
        # transcript and outcome must still reach Kokila.
        done = asyncio.ensure_future(run.finish())
        _finishing.add(done)
        done.add_done_callback(_finishing.discard)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(done)


_finishing: set[asyncio.Future] = set()
