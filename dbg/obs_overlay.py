"""Put the rig's status caption into the stream: a text source in OBS that
reads ``run/live_status.txt`` (see dbg/live_status.py), at the top left of
the scene on air.

    python3 -m dbg.obs_overlay            # create it, or update it and put it back in place
    python3 -m dbg.obs_overlay --remove   # take it out again

It talks to OBS over obs-websocket (v5, ``ws://127.0.0.1:4455``) with the
password OBS keeps in its own config (``plugin_config/obs-websocket/config.json``
of the Flatpak or of the native OBS; ``[obs]`` in ``debugger.toml`` names
another, and the source's name, font and place); nothing is sent anywhere else.
Run it once: from then on OBS reads the file by itself, and the rig only
writes it.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import inspect
import json
import sys
from pathlib import Path

import websockets  # websockets >= 14 supports proxy=None (also falls back cleanly on older versions)

from .config import CFG, ROOT, path_of
from .live_status import status_path

# [obs] in debugger.toml: the name of the text source, where OBS keeps its websocket password (the Flatpak's
# config and the native one are tried when none is named), the font (one OBS can see: a Flatpak does not see
# the host's fonts) and where in the scene the caption is put
OBS = CFG["obs"]
NAME = OBS["source"]
OBS_CONFIGS = [path_of(OBS["config"], ROOT)] if OBS["config"] else [
    Path.home() / ".var/app/com.obsproject.Studio/config/obs-studio/plugin_config/obs-websocket/config.json",
    Path.home() / ".config/obs-studio/plugin_config/obs-websocket/config.json"]
URL = OBS["url"]
FONT = {"face": OBS["font"], "size": OBS["font_size"], "style": "Medium", "flags": 0}
POSITION = tuple(OBS["position"])


def settings() -> dict:
    return {
        "from_file": True,
        "text_file": str(status_path()),
        "font": FONT,
        "outline": True,
        "drop_shadow": True,
        "color1": 0xFFFFFFFF,
        "color2": 0xFFFFFFFF,
        "word_wrap": False,
    }


TIMEOUT = 10.0


class Obs:
    def __init__(self, socket):
        self.socket = socket
        self.next_id = 0

    @classmethod
    async def connect(cls, url: str, password: str | None, timeout: float = TIMEOUT):
        kwargs: dict = {"max_size": None}
        if "proxy" in inspect.signature(websockets.connect).parameters:
            kwargs["proxy"] = None
        try:
            socket = await asyncio.wait_for(websockets.connect(url, **kwargs), timeout=timeout)
        except asyncio.TimeoutError:
            raise SystemExit(f"OBS did not connect at {url} within {timeout:g}s") from None
        try:
            hello = json.loads(await asyncio.wait_for(socket.recv(), timeout=timeout))["d"]
            identify = {"rpcVersion": 1}
            auth = hello.get("authentication")
            if auth:
                if not password:
                    raise SystemExit("OBS wants a password and none was found in its config")
                secret = base64.b64encode(hashlib.sha256((password + auth["salt"]).encode()).digest()).decode()
                identify["authentication"] = base64.b64encode(
                    hashlib.sha256((secret + auth["challenge"]).encode()).digest()).decode()
            await asyncio.wait_for(socket.send(json.dumps({"op": 1, "d": identify})), timeout=timeout)
            message = json.loads(await asyncio.wait_for(socket.recv(), timeout=timeout))
        except asyncio.TimeoutError:
            await socket.close()
            raise SystemExit(f"OBS handshake timed out after {timeout:g}s") from None
        except Exception:
            await socket.close()
            raise
        if message.get("op") != 2:
            await socket.close()
            raise SystemExit(f"OBS did not accept the connection: {message}")
        return cls(socket)

    async def call(self, kind: str, data: dict | None = None, check: bool = True,
                   timeout: float = TIMEOUT) -> dict:
        self.next_id += 1
        request_id = str(self.next_id)
        await asyncio.wait_for(
            self.socket.send(json.dumps({"op": 6, "d": {"requestType": kind, "requestId": request_id,
                                                        "requestData": data or {}}})),
            timeout=timeout,
        )
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise SystemExit(f"OBS did not answer {kind} within {timeout:g}s")
            try:
                raw = await asyncio.wait_for(self.socket.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                raise SystemExit(f"OBS did not answer {kind} within {timeout:g}s") from None
            message = json.loads(raw)
            if message.get("op") == 7 and message["d"].get("requestId") == request_id:
                status = message["d"]["requestStatus"]
                if check and not status.get("result"):
                    raise SystemExit(f"OBS refused {kind}: {status.get('comment') or status.get('code')}")
                return message["d"].get("responseData") or {}


async def main(remove: bool) -> int:
    password = None
    for path in OBS_CONFIGS:
        if path.exists():
            password = json.loads(path.read_text()).get("server_password") or None
            break
    obs = await Obs.connect(URL, password)
    try:
        scene = (await obs.call("GetCurrentProgramScene"))["currentProgramSceneName"]
        names = {item["inputName"] for item in (await obs.call("GetInputList"))["inputs"]}
        if remove:
            if NAME in names:
                await obs.call("RemoveInput", {"inputName": NAME})
                print(f"removed '{NAME}'")
            return 0
        if NAME in names:
            await obs.call("SetInputSettings", {"inputName": NAME, "inputSettings": settings(), "overlay": True})
            found = await obs.call("GetSceneItemId", {"sceneName": scene, "sourceName": NAME}, check=False)
            item = found.get("sceneItemId")
            if item is None:
                item = (await obs.call("CreateSceneItem", {"sceneName": scene, "sourceName": NAME}))["sceneItemId"]
        else:
            item = (await obs.call("CreateInput", {"sceneName": scene, "inputName": NAME,
                                                   "inputKind": "text_ft2_source_v2",
                                                   "inputSettings": settings(),
                                                   "sceneItemEnabled": True}))["sceneItemId"]
        await obs.call("SetSceneItemTransform", {"sceneName": scene, "sceneItemId": item, "sceneItemTransform": {
            "positionX": POSITION[0], "positionY": POSITION[1], "alignment": 5,
            "scaleX": 1.0, "scaleY": 1.0, "rotation": 0.0}})
        # on top of everything else in the scene
        items = (await obs.call("GetSceneItemList", {"sceneName": scene}))["sceneItems"]
        await obs.call("SetSceneItemIndex", {"sceneName": scene, "sceneItemId": item,
                                             "sceneItemIndex": len(items) - 1})
        await obs.call("SetSceneItemEnabled", {"sceneName": scene, "sceneItemId": item, "sceneItemEnabled": True})
        print(f"'{NAME}' in scene '{scene}' at the left, reading {status_path()}")
        return 0
    finally:
        await obs.socket.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--remove", action="store_true", help="take the caption out of OBS")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.remove)))
