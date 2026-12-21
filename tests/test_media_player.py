"""Test Uma playback through Home Assistant services and signed media URLs."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from homeassistant.components import media_source
from homeassistant.components.media_player import MediaPlayerEntityFeature as Feature
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util
from py_uma import NodeUnavailable, PlayerAction, PlayerState, SpeakerPlayback
from pytest_homeassistant_custom_component.common import async_fire_time_changed_exact
from yarl import URL

PLAYER = "media_player.kitchen"
TRACK = "https://music.example/track.mp3"
TARGET = {"entity_id": PLAYER}


async def play(hass, media_id=TRACK, *, player=PLAYER, **kwargs):
    """Call the standard media playback service."""
    await hass.services.async_call(
        "media_player",
        "play_media",
        {"media_content_type": "music", "media_content_id": media_id, **kwargs},
        target={"entity_id": player},
        blocking=True,
    )


async def test_reported_player(hass, setup_speaker, snapshot, updates, entity_registry):
    """The speaker drives playback, volume and mute, including transient states."""
    await setup_speaker(snapshot)
    assert (
        entity_registry.async_get(PLAYER).unique_id
        == f"{snapshot.node_id:016x}_speaker"
    )
    state = hass.states.get(PLAYER)
    assert state.state == "idle"
    assert state.attributes["device_class"] == "speaker"
    assert state.attributes["volume_level"] == 0.3
    assert state.attributes["is_volume_muted"] is False
    assert state.attributes["supported_features"] == (
        Feature.PLAY
        | Feature.PAUSE
        | Feature.STOP
        | Feature.VOLUME_SET
        | Feature.VOLUME_MUTE
        | Feature.VOLUME_STEP
        | Feature.PLAY_MEDIA
        | Feature.MEDIA_ANNOUNCE
        | Feature.BROWSE_MEDIA
    )
    for playback, expected in (
        (SpeakerPlayback.BUFFERING, "playing"),
        (SpeakerPlayback.PLAYING, "playing"),
        (SpeakerPlayback.PAUSED, "paused"),
        (SpeakerPlayback.ANNOUNCING, "playing"),
        (SpeakerPlayback.PAUSED, "paused"),
        (SpeakerPlayback.UNKNOWN, "unavailable"),
        (SpeakerPlayback.IDLE, "idle"),
    ):
        await updates.put(replace(snapshot, player=PlayerState(playback, 0.25, True)))
        await hass.async_block_till_done()
        assert hass.states.get(PLAYER).state == expected
    state = hass.states.get(PLAYER)
    assert state.attributes["volume_level"] == 0.25
    assert state.attributes["is_volume_muted"] is True


async def test_controls(hass, setup_speaker, snapshot, client):
    """Route native transport and local volume commands without optimistic updates."""
    await setup_speaker(snapshot)
    for service, data in (
        ("media_play", {}),
        ("media_pause", {}),
        ("volume_set", {"volume_level": 0.0}),
        ("volume_up", {}),
        ("volume_down", {}),
        ("volume_mute", {"is_volume_muted": True}),
        ("volume_mute", {"is_volume_muted": False}),
        ("media_stop", {}),
    ):
        await hass.services.async_call(
            "media_player", service, data, target=TARGET, blocking=True
        )
    await hass.services.async_call(
        "uma", "stop_announcement", target=TARGET, blocking=True
    )
    node = snapshot.node_id
    assert client.player_command.await_args_list == [
        call(node, PlayerAction.PLAY),
        call(node, PlayerAction.PAUSE),
        call(node, PlayerAction.SET_VOLUME, volume=0.0),
        call(node, PlayerAction.VOLUME_UP),
        call(node, PlayerAction.VOLUME_DOWN),
        call(node, PlayerAction.SET_MUTED, muted=True),
        call(node, PlayerAction.SET_MUTED, muted=False),
        call(node, PlayerAction.STOP),
        call(node, PlayerAction.STOP_ANNOUNCEMENT),
    ]
    assert hass.states.get(PLAYER).attributes["volume_level"] == 0.3


async def test_direct_urls(hass, setup_speaker, snapshot, client):
    """Send native URLs unchanged and refuse invalid playback requests."""
    await setup_speaker(snapshot)
    url = "https://music.example/track.flac"
    await play(hass, url, extra={"bypass_proxy": True}, enqueue="replace")
    client.player_command.assert_awaited_once_with(
        snapshot.node_id, PlayerAction.PLAY_URL, url=url
    )
    for invalid in (
        "",
        "http://bad:port/clip",
        "http://[bad/clip",
        "file:///tmp/track.wav",
        "ftp://example.org/music",
        "not-a-url",
    ):
        with pytest.raises(ServiceValidationError):
            await play(hass, invalid)
    with pytest.raises(ServiceValidationError):
        await play(hass, enqueue="add")
    assert client.player_command.await_count == 1


async def tick(hass):
    """Advance the player reader one interval."""
    async_fire_time_changed_exact(hass, dt_util.utcnow() + timedelta(milliseconds=260))
    await hass.async_block_till_done()


async def test_short_announcement(hass, setup_speaker, snapshot, client, updates):
    """Report brief speech over paused music without waiting for a full snapshot."""
    paused = replace(snapshot.player, playback=SpeakerPlayback.PAUSED)
    await setup_speaker(replace(snapshot, player=paused))

    client.player_state.return_value = replace(
        paused, playback=SpeakerPlayback.ANNOUNCING
    )
    await tick(hass)
    client.player_state.assert_awaited_once_with(snapshot.node_id, timeout=0.2)
    assert hass.states.get(PLAYER).state == "playing"
    client.player_state.side_effect = TimeoutError
    await tick(hass)
    assert hass.states.get(PLAYER).state == "playing"
    client.player_state.side_effect = None
    client.player_state.return_value = paused
    await tick(hass)
    assert hass.states.get(PLAYER).state == "paused"

    await updates.put(NodeUnavailable(snapshot.node_id))
    await hass.async_block_till_done()
    client.player_state.reset_mock()
    await tick(hass)
    assert hass.states.get(PLAYER).state == "unavailable"
    client.player_state.assert_not_awaited()


async def test_player_read_lifetime(
    hass, setup_speaker, snapshot, client, entry, updates
):
    """Keep newer samples, avoid concurrent reads and cancel on removal."""
    await setup_speaker(snapshot)
    reply = asyncio.Future()

    async def read(*args, **kwargs):
        return await reply

    client.player_state.side_effect = read
    await tick(hass)
    await tick(hass)
    assert client.player_state.await_count == 1
    paused = replace(snapshot.player, playback=SpeakerPlayback.PAUSED)
    await updates.put(replace(snapshot, player=paused))
    await hass.async_block_till_done()
    reply.set_result(snapshot.player)
    await hass.async_block_till_done()
    assert hass.states.get(PLAYER).state == "paused"

    reply = asyncio.Future()
    await tick(hass)
    assert client.player_state.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert reply.cancelled()


async def test_reduced_capabilities(hass, setup_speaker, snapshot, client):
    """Do not offer unsupported playback actions."""
    info = replace(
        snapshot.catalog.info,
        player_actions=(PlayerAction.PLAY_URL, PlayerAction.SET_VOLUME),
    )
    await setup_speaker(replace(snapshot, catalog=replace(snapshot.catalog, info=info)))
    assert hass.states.get(PLAYER).attributes["supported_features"] == (
        Feature.PLAY_MEDIA | Feature.BROWSE_MEDIA | Feature.VOLUME_SET
    )
    with pytest.raises(ServiceValidationError):
        await play(hass, announce=True, extra={"bypass_proxy": True})
    client.player_command.assert_not_awaited()
    for service, level in (("volume_up", 0.35), ("volume_down", 0.25)):
        await hass.services.async_call(
            "media_player", service, target=TARGET, blocking=True
        )
        client.player_command.assert_awaited_with(
            snapshot.node_id, PlayerAction.SET_VOLUME, volume=pytest.approx(level)
        )


async def test_local_media(hass, setup_speaker, snapshot, client, tmp_path):
    """Browse and resolve local audio in Home Assistant's media library."""
    hass.config.media_dirs = {"local": str(tmp_path)}
    hass.config.internal_url = "http://ha.example:8123"
    (tmp_path / "song.flac").touch()
    (tmp_path / "cover.jpg").touch()
    await setup_speaker(snapshot)
    response = await hass.services.async_call(
        "media_player",
        "browse_media",
        {"media_content_id": "media-source://media_source/local"},
        target=TARGET,
        blocking=True,
        return_response=True,
    )
    (item,) = response[PLAYER].children
    await play(hass, item.media_content_id, extra={"bypass_proxy": True})
    url = URL(client.player_command.await_args.kwargs["url"])
    assert url.path == "/media/local/song.flac"
    assert "authSig" in url.query


@pytest.mark.parametrize(
    ("announcement", "action", "codec", "channels"),
    [
        (False, PlayerAction.PLAY_URL, "flac", "2"),
        (True, PlayerAction.ANNOUNCE, "wav", "1"),
    ],
)
async def test_media_conversion(
    hass,
    setup_speaker,
    snapshot,
    client,
    hass_client_no_auth,
    announcement,
    action,
    codec,
    channels,
):
    """Resolve music and speech and serve each signed conversion exactly once."""
    await setup_speaker(snapshot)
    http = await hass_client_no_auth()
    hass.config.internal_url = "http://ha.example:8123"
    source = (
        "media-source://tts/test?message=hello"
        if announcement
        else "media-source://media_source/local/sample.mp3"
    )
    path = "/api/tts_proxy/clip.mp3" if announcement else "/media/local/sample.mp3"
    media = media_source.PlayMedia(url=path, mime_type="audio/mpeg")
    with patch.object(
        media_source, "async_resolve_media", return_value=media
    ) as resolve:
        await play(hass, source, announce=announcement)
    resolve.assert_awaited_once_with(hass, source, PLAYER)
    command = client.player_command.await_args
    assert command.args == (snapshot.node_id, action)
    url = URL(command.kwargs["url"])
    assert url.host == "ha.example"
    assert "authSig" in url.query
    assert (await http.get(url.path)).status == 401
    process = MagicMock(returncode=0)
    process.stdout.read = AsyncMock(side_effect=[b"audio", b""])
    process.wait = AsyncMock(return_value=0)
    with patch("asyncio.create_subprocess_exec", return_value=process) as run:
        result = await http.get(url.raw_path_qs)
        assert result.status == 200
        assert result.content_type == f"audio/{codec}"
        assert await result.read() == b"audio"
        assert (await http.get(url.raw_path_qs)).status == 404
    args = run.await_args.args
    resolved = URL(args[args.index("-i") + 1])
    assert resolved.host == "ha.example"
    assert resolved.path == path
    if not announcement:
        assert "authSig" in resolved.query
    assert args[args.index("-f") + 1] == codec
    assert args[args.index("-ar") + 1] == "48000"
    assert args[args.index("-ac") + 1] == channels
    assert args[args.index("-sample_fmt") + 1] == "s16"


async def test_stream_lifetime(
    hass, setup_speaker, snapshot, client, hass_client_no_auth, entry
):
    """Music survives announcements and failed replacements. Unload revokes URLs."""
    await setup_speaker(snapshot)
    http = await hass_client_no_auth()
    hass.config.internal_url = "http://ha.example:8123"
    await play(hass)
    music = URL(client.player_command.await_args.kwargs["url"]).raw_path_qs
    client.player_command.side_effect = OSError("unavailable")
    with pytest.raises(HomeAssistantError):
        await play(hass)
    failed = URL(client.player_command.await_args.kwargs["url"]).raw_path_qs
    assert (await http.get(failed)).status == 404
    client.player_command.side_effect = None
    await play(hass, announce=True)
    speech = URL(client.player_command.await_args.kwargs["url"]).raw_path_qs
    await hass.services.async_call(
        "uma", "stop_announcement", target=TARGET, blocking=True
    )
    assert (await http.get(speech)).status == 404

    process = MagicMock(returncode=None)
    process.stdout = asyncio.StreamReader()
    process.communicate = AsyncMock()
    with patch("asyncio.create_subprocess_exec", return_value=process):
        response = await http.get(music)
        assert response.status == 200
        process.kill.assert_not_called()
        await play(hass)
        await hass.async_block_till_done()
    response.close()
    process.kill.assert_called_once()
    process.communicate.assert_awaited_once()
    replacement = URL(client.player_command.await_args.kwargs["url"]).raw_path_qs
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await http.get(replacement)).status == 404


async def test_unload_during_command(
    hass, setup_speaker, snapshot, client, hass_client_no_auth, entry, updates
):
    """A late reply cannot restore a revoked URL or interrupt a reloaded player."""
    await setup_speaker(snapshot)
    http = await hass_client_no_auth()
    hass.config.internal_url = "http://ha.example:8123"

    async def reload_before_reply(node_id, action, *, url):
        assert await hass.config_entries.async_unload(entry.entry_id)
        await updates.put(snapshot)
        assert await hass.config_entries.async_setup(entry.entry_id)
        client.player_command.side_effect = None
        await play(hass)

    client.player_command.side_effect = reload_before_reply
    await play(hass)
    old, new = client.player_command.await_args_list
    process = MagicMock(returncode=0)
    process.stdout.read = AsyncMock(side_effect=[b"audio", b""])
    process.wait = AsyncMock(return_value=0)
    with patch("asyncio.create_subprocess_exec", return_value=process):
        assert (await http.get(URL(old.kwargs["url"]).raw_path_qs)).status == 404
        assert (await http.get(URL(new.kwargs["url"]).raw_path_qs)).status == 200


async def test_unload_during_resolution(hass, setup_speaker, snapshot, client, entry):
    """Media resolved after removal cannot issue a command."""
    await setup_speaker(snapshot)

    async def resolve(*args):
        assert await hass.config_entries.async_unload(entry.entry_id)
        return media_source.PlayMedia(url=TRACK, mime_type="audio/mpeg")

    with patch.object(media_source, "async_resolve_media", side_effect=resolve):
        await play(hass, "media-source://tts/test?message=hello", announce=True)
    client.player_command.assert_not_awaited()


async def test_player_rename(hass, setup_speaker, snapshot, client, entity_registry):
    """The renamed entity can start fresh playback."""
    await setup_speaker(snapshot)
    renamed = "media_player.office"
    entity_registry.async_update_entity(PLAYER, new_entity_id=renamed)
    await hass.async_block_till_done()
    url = "https://music.example/song.wav"
    await play(hass, url, player=renamed, extra={"bypass_proxy": True})
    client.player_command.assert_awaited_once_with(
        snapshot.node_id, PlayerAction.PLAY_URL, url=url
    )
