"""Stream converted audio to Uma speakers."""

import asyncio
import logging
import secrets
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta

from aiohttp import web
from homeassistant.components import ffmpeg
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import service
from homeassistant.util.hass_dict import HassKey
from py_uma import MediaFormat, SpeakerInfo
from yarl import URL

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def _source_url(hass: HomeAssistant, media_id: str) -> str:
    """Resolve and sign local paths and require an HTTP(S) source."""
    if media_id and media_id.isprintable():
        with suppress(ValueError):
            source = async_process_play_media_url(hass, media_id)
            url = URL(source)
            if url.scheme in ("http", "https") and url.host and " " not in url.host:
                return source
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="invalid_media_url"
    )


def _preferred_format(info: SpeakerInfo, announcement: bool) -> MediaFormat | None:
    for fmt in info.formats:
        if (
            fmt.announcement == announcement
            and fmt.format in ("flac", "wav")
            and fmt.bits_per_sample == 16
        ):
            return fmt
    return None


@dataclass(slots=True)
class MediaSlot:
    """Track one player's accepted stream and its proposed replacement."""

    announcement: bool
    current: str | None = None
    pending: str | None = None


@dataclass(slots=True)
class _Stream:
    source: str
    audio: MediaFormat
    task: asyncio.Task[web.StreamResponse] | None = None


class MediaProxy(HomeAssistantView):
    """Serve one signed URL per playback request."""

    url = "/api/uma/media/{token}"
    name = "api:uma:media"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.binary = ffmpeg.get_ffmpeg_manager(hass).binary
        self._streams: dict[str, _Stream] = {}

    @contextmanager
    def prepare(
        self,
        slot: MediaSlot,
        info: SpeakerInfo,
        media_id: str,
        *,
        bypass: bool,
    ) -> Iterator[str]:
        """Replace only the accepted request's stream, preserving music under speech."""
        source = _source_url(self.hass, media_id)
        audio = None if bypass else _preferred_format(info, slot.announcement)
        if audio is None:
            yield source
            self.stop(slot)
            return

        token = secrets.token_urlsafe(16)
        path = async_sign_path(
            self.hass,
            self.url.format(token=token),
            timedelta(minutes=1),
            use_content_user=True,
        )
        self._streams[token] = _Stream(source, audio)
        slot.pending = token
        try:
            yield async_process_play_media_url(self.hass, path)
        except BaseException:
            slot.pending = None
            self._cancel(token)
            raise
        if slot.pending == token:
            slot.pending = None
            self.stop(slot)
            slot.current = token

    def stop(self, slot: MediaSlot) -> None:
        """Invalidate both URLs, even if a command is still awaiting its reply."""
        if slot.current:
            self._cancel(slot.current)
            slot.current = None
        if slot.pending:
            self._cancel(slot.pending)
            slot.pending = None

    def _cancel(self, token: str) -> None:
        if (stream := self._streams.pop(token, None)) and stream.task:
            stream.task.cancel()

    async def get(self, request: web.Request, token: str) -> web.StreamResponse:
        """Start conversion on the speaker's first GET."""
        stream = self._streams.get(token)
        if not stream or stream.task:
            raise web.HTTPNotFound
        stream.task = self.hass.async_create_background_task(
            self._convert(request, stream), "Uma audio conversion"
        )
        try:
            return await stream.task
        finally:
            self._streams.pop(token, None)

    async def _convert(
        self, request: web.Request, stream: _Stream
    ) -> web.StreamResponse:
        audio = stream.audio
        proc = await asyncio.create_subprocess_exec(
            self.binary,
            "-nostdin",
            "-protocol_whitelist",
            "http,https,tcp,tls",
            "-rw_timeout",
            "30000000",
            "-i",
            stream.source,
            "-vn",
            "-map_metadata",
            "-1",
            "-f",
            audio.format,
            "-ar",
            str(audio.sample_rate_hz),
            "-ac",
            str(audio.channels),
            "-sample_fmt",
            "s16",
            "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdout
        response = web.StreamResponse()
        response.content_type = f"audio/{audio.format}"
        try:
            await response.prepare(request)
            while chunk := await proc.stdout.read(16384):
                await response.write(chunk)
            if await proc.wait():
                _LOGGER.warning("FFmpeg could not convert Uma audio")
        except asyncio.CancelledError:
            if request.transport:
                request.transport.abort()
            raise
        except ConnectionResetError:
            pass
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                # Drain a full stdout pipe even if the speaker stopped reading.
                await proc.communicate()
        return response


DATA_PROXY: HassKey[MediaProxy] = HassKey(f"{DOMAIN}.media")


@callback
def async_setup_media(hass: HomeAssistant) -> None:
    """Register the media endpoint and announcement action."""
    proxy = hass.data[DATA_PROXY] = MediaProxy(hass)
    hass.http.register_view(proxy)
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        "stop_announcement",
        entity_domain=Platform.MEDIA_PLAYER,
        schema=None,
        func="async_stop_announcement",
    )
