"""Fish Audio character TTS for QQ messages.

Commands
--------
``/说 文本`` uses the default voice (37).
``/说 %角色 文本`` selects a voice from :data:`VOICE_IDS`.
``/说 list`` sends an image of the enabled voice names.

The voice IDs are public Fish Audio model IDs.  The API key is deliberately
read only from the environment and is never stored in this source file.
"""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from pathlib import Path
from typing import Final

import httpx
from nonebot import get_plugin_config, on_message
from nonebot.adapters import Event
from nonebot.adapters.qq import Bot, MessageSegment
from nonebot.adapters.qq.event import C2CMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.exception import ActionFailed, ApiNotAvailable, NetworkError
from nonebot.log import logger
from nonebot.typing import T_State
from pydantic import BaseModel, Field

from ..image import send_image as send_image_result
from ..image.operations import Result


class Config(BaseModel):
    """Runtime settings loaded from ``.env`` or ``.env.prod``."""

    fish_api_key: str = ""
    fish_api_base_url: str = "https://api.fish.audio"
    fish_tts_model: str = "s3-pro-free"
    fish_tts_language: str = "zh-CN"
    fish_tts_timeout: float = Field(default=65.0, ge=5.0, le=180.0)
    fish_tts_max_text_length: int = Field(default=300, ge=1, le=2000)


config = get_plugin_config(Config)

SpeakEvent = C2CMessageCreateEvent | GroupMessageCreateEvent
DEFAULT_ROLE: Final = "37"

# Prefer Chinese-labelled references from the public Fish Audio directory.
VOICE_IDS: Final[dict[str, str]] = {
    "37": "39180c7390c04948be7a6b023cb24c8f",
    "维尔汀": "8bf4081d890c49a59f6f900caeb8a54d",
    "十四行诗": "d68296d3412849918f6412531c7083ca",
    "马库斯": "b08490c13f524a9c9de2676311d4983e",
    "斯奈德": "928810b4ecb24aaea0c5aefa56ebbafe",
    "伊索尔德": "792510777ae143568ecd79f9484bfee3",
    "卡卡尼亚": "e9f38aebd80a46799e99d013963f5c23",
    "远旅": "4c5fe08dd5664b218da4a5edcbc13d97",
    "纸信圈儿": "2053b224ba0e4617ab4df0bc064eda92",
    "星锑": "f5ad9dc1528f487083759248e305a973",
    "泥鯭的士": "1d769c6088914d68a1ccf9b770298f82",
    "千早爱音": "c5c17c9709384ba9a4b294662a2af0b1",
    "丰川祥子": "8ce20e146c9545619e5f6f4c95564a2d",
    "长崎素世": "adf4c48fa2e944ec8c8c743b4aa2e003",
    "要乐奈": "42fce205364e4aac9d4c782680e99ac4",
    "椎名立希": "9f8127c5fe124dbbb98710b748637f37",
    "高松灯": "b4f70fdef5f943c2bf43db00e80ad680",
    "三角初华": "7aacbd4142e741379c0063b9d4606a7c",
    "八幡海铃": "4b56269d7dbe44b4a477f8251f181b9c",
    "若叶睦": "12bc421f1dfd424f9616da7545fd0aeb",
    "祐天寺若麦": "4570927b801f40289ad7aeb4c93b7fac",
    "卢本伟": "24d524b57c5948f598e9b74c4dacc7ab",
    "孙笑川": "e80ea225770f42f79d50aa98be3cedfc",
    "电棍": "703b0f7a5b7848f3bdfb7698ddb1899b",
    "东雪莲": "94abfed6539d48d281fdb06dc0e09664",
    "嘉然": "e11b0496fc9f4cb180db1dd238f67833",
    "永雏塔菲": "55b28b196e1c4fff9a55cd32a46eff25",
    "后藤一里": "ea5337b59dca4ce5b6cff273bef9b6ad",
    "喜多郁代": "0bd831dda1a34974ab3e00676d0e8f42",
    "伊地知虹夏": "ccdb58867c584a329a38a7bf44243b73",
    "山田凉": "82a7576ebd634931b2926b64fc8e23ac",
    "丁真": "54a5170264694bfc8e9ad98df7bd89c3",
    "刘华强": "de7edb5280dd4c29967530e3dd2e41b2",
    "马保国": "794ed17659b243f69cfe6838b03fd31a",
    "蔡徐坤": "e4642e5edccd4d9ab61a69e82d4f8a14",
    "河原木桃香": "5c50ab54eecd47599a164417056818ae",
    "井芹仁菜": "4ca68a299cb24ae599dbb828dc31a73c",
    "安和昴": "b81c73d048e043b49f5624b5a0be17da",
    "御坂美琴": "1dfbfee71733485d88a8f4f95fe82ab4",
    "芙莉莲": "3e4d807aa63b40208d50231de3c8e75a",
    "伊蕾娜": "0cdc4b148a0c4ff98651e21f9edffdac",
    "鹿目圆": "288e800ccae34d91ae1790f04a361b5c",
    "晓美焰": "7aa1cb370fa14fd1845931b2a8eabeee",
    "蒋介石": "918a8277663d476b95e2c4867da0f6a6",
}
ROOT = Path(__file__).resolve().parents[2]
VOICE_LIST_PATH = ROOT / "assets" / "images" / "speak.png"

_COMMAND = re.compile(r"^/说(?:\s+(?P<argument>[\s\S]*))?$")
_recent: OrderedDict[tuple[str, str, str], float] = OrderedDict()
_cache: OrderedDict[tuple[str, str, str, str], bytes] = OrderedDict()
_cache_limit = 16
_generation_lock = asyncio.Semaphore(2)


async def speak_rule(event: Event, state: T_State) -> bool:
    if not isinstance(event, (C2CMessageCreateEvent, GroupMessageCreateEvent)):
        return False
    match = _COMMAND.fullmatch(event.get_plaintext().strip())
    if not match:
        return False
    argument = (match.group("argument") or "").strip()
    if argument.lower() == "list":
        state["speak_list"] = True
        return True
    if not argument:
        state["speak_error"] = "用法：/说 文本，或 /说 %角色 文本。"
        return True

    role = DEFAULT_ROLE
    text = argument
    if argument.startswith(("%", "％")):
        selected = argument[1:].lstrip()
        role_match = re.match(r"^(?P<role>\S+)\s+(?P<text>[\s\S]+)$", selected)
        if role_match is None:
            state["speak_error"] = f"请在角色名后输入文本，例如：/说 %{DEFAULT_ROLE} 你好。"
            return True
        role = role_match.group("role")
        text = role_match.group("text").strip()
    if role not in VOICE_IDS:
        state["speak_error"] = f"未找到角色“{role}”，请使用 /说 list 查看列表。"
        return True
    if not text:
        state["speak_error"] = "请输入需要合成的文字。"
        return True
    if len(text) > config.fish_tts_max_text_length:
        state["speak_error"] = f"文字太长，最多 {config.fish_tts_max_text_length} 个字符。"
        return True
    state["speak_role"] = role
    state["speak_text"] = text
    return True


speak = on_message(rule=speak_rule, priority=10, block=True)


async def send_text(bot: Bot, event: SpeakEvent, text: str):
    event._reply_seq += 1
    payload = {"message": MessageSegment.text(text), "msg_id": event.id, "msg_seq": event._reply_seq}
    if isinstance(event, GroupMessageCreateEvent):
        return await bot.send_to_group(group_openid=event.group_openid, **payload)
    return await bot.send_to_c2c(openid=event.author.user_openid, **payload)


async def send_voice(bot: Bot, event: SpeakEvent, audio: bytes):
    event._reply_seq += 1
    message = MessageSegment.file_audio(audio, "yiyin-speak.mp3")
    payload = {"message": message, "msg_id": event.id, "msg_seq": event._reply_seq}
    if isinstance(event, GroupMessageCreateEvent):
        return await bot.send_to_group(group_openid=event.group_openid, **payload)
    return await bot.send_to_c2c(openid=event.author.user_openid, **payload)


async def synthesize(role: str, text: str) -> bytes:
    api_key = config.fish_api_key.strip()
    if not api_key:
        raise RuntimeError("Fish Audio API 尚未配置，请在 .env.prod 填写 FISH_API_KEY。")
    cache_key = (config.fish_tts_model, config.fish_tts_language, role, text)
    if cached := _cache.get(cache_key):
        _cache.move_to_end(cache_key)
        return cached

    headers = {
        "Authorization": f"Bearer {api_key}",
        "model": config.fish_tts_model,
        "Accept": "audio/mpeg",
    }
    payload: dict[str, object] = {
        "text": text,
        "reference_id": VOICE_IDS[role],
        "format": "mp3",
    }
    if config.fish_tts_language.strip():
        payload["language"] = config.fish_tts_language.strip()
    async with _generation_lock:
        try:
            async with httpx.AsyncClient(base_url=config.fish_api_base_url.rstrip("/"),
                                         timeout=config.fish_tts_timeout) as client:
                response = await client.post("/v1/tts", headers=headers, json=payload)
        except httpx.TimeoutException as error:
            raise RuntimeError("语音合成超时，请稍后重试。") from error
        except httpx.HTTPError as error:
            raise RuntimeError("连接 Fish Audio 失败，请稍后重试。") from error

    if response.status_code in {401, 403}:
        raise RuntimeError("Fish Audio API Key 无效或已失效。")
    if response.status_code == 402:
        raise RuntimeError("Fish Audio 账户余额不足，或免费模型达到使用限制。")
    if response.status_code == 429:
        raise RuntimeError("Fish Audio 请求过于频繁，请稍后重试。")
    if response.status_code >= 400:
        logger.warning("Fish Audio 返回 HTTP {}：{}", response.status_code, response.text[:240])
        raise RuntimeError("Fish Audio 暂时无法合成这段文字。")
    if not response.content or not response.headers.get("content-type", "").lower().startswith("audio/"):
        raise RuntimeError("Fish Audio 返回了无效的音频数据。")
    if len(response.content) > 10 * 1024 * 1024:
        raise RuntimeError("生成的音频过大，请缩短文字后重试。")

    _cache[cache_key] = response.content
    _cache.move_to_end(cache_key)
    while len(_cache) > _cache_limit:
        _cache.popitem(last=False)
    return response.content


@speak.handle()
async def handle_speak(bot: Bot, event: SpeakEvent, state: T_State):
    now = asyncio.get_running_loop().time()
    while _recent and (next(iter(_recent.values())) <= now - 300 or len(_recent) >= 4096):
        _recent.popitem(last=False)
    key = (bot.self_id, event.get_session_id(), event.id)
    if key in _recent:
        return
    _recent[key] = now
    try:
        if state.get("speak_list"):
            try:
                image = await asyncio.to_thread(VOICE_LIST_PATH.read_bytes)
            except OSError:
                logger.warning("无法读取音色列表图片，改为发送文字名单。")
                await send_text(bot, event, "\n".join(VOICE_IDS))
                return
            await send_image_result(bot, event, Result(image, VOICE_LIST_PATH.name))
            return
        if error := state.get("speak_error"):
            await send_text(bot, event, error)
            return
        audio = await synthesize(state["speak_role"], state["speak_text"])
        await send_voice(bot, event, audio)
    except RuntimeError as error:
        await send_text(bot, event, str(error))
    except NetworkError:
        logger.warning("QQ 语音发送连接中断，送达结果未知，未自动重复发送")
    except (ActionFailed, ApiNotAvailable) as error:
        logger.warning("QQ 语音发送失败：{}", type(error).__name__)
        await send_text(bot, event, "语音发送失败，请稍后重试。")
    except BaseException:
        _recent.pop(key, None)
        raise
