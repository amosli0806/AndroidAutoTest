# utils/sound_alert.py
"""轻量级提示音播放：指令或性能检测自动完成/结束时提醒用户。

Windows 下播放内置合成的「叮—咚」双音提示音（合成后写到临时 WAV 文件再异步播放，
不依赖随包音频文件；Windows 不支持从内存异步播放），其他平台回退到 QApplication.beep()。
带 0.5 秒防抖，避免批量指令同时结束时连响。
"""
import io
import math
import os
import struct
import sys
import tempfile
import threading
import time
import wave

from utils.settings import Settings

_DEBOUNCE_SECONDS = 0.5
_lock = threading.Lock()
_last_played = 0.0
_wav_bytes = None
_wav_path = None


def _build_chime_wav() -> bytes:
    """合成「叮—咚」双音提示音。

    G5(784Hz) → D6(1175Hz) 上行纯五度，带少量泛音和指数衰减，
    听感像清脆的铃音，比系统默认蜂鸣更有辨识度。
    """
    sample_rate = 44100
    # (开始秒, 时长秒, 基频Hz, 振幅, 衰减时间常数秒)
    notes = (
        (0.000, 0.180, 783.99, 0.55, 0.055),
        (0.085, 0.270, 1174.66, 0.60, 0.075),
    )
    total_sec = max(start + dur for start, dur, *_ in notes) + 0.01
    total_samples = int(sample_rate * total_sec)
    samples = [0.0] * total_samples

    for start, dur, freq, amp, tau in notes:
        i0 = int(start * sample_rate)
        n = int(dur * sample_rate)
        attack = max(1, int(0.005 * sample_rate))
        for i in range(n):
            t = i / sample_rate
            # 5ms 快速起音，避免咔哒声
            if i < attack:
                env = i / attack
            else:
                env = math.exp(-(t - attack / sample_rate) / tau)
            # 在音符末尾做短暂收尾淡出
            fade = min(1.0, (n - i) / (0.012 * sample_rate))
            env = env * fade * amp
            phase = 2.0 * math.pi * freq * t
            # 基频 + 少量 2/3 次泛音，接近铃音音色
            value = (math.sin(phase)
                     + 0.22 * math.sin(2.0 * phase)
                     + 0.07 * math.sin(3.0 * phase))
            samples[i0 + i] += value * env

    pcm = bytearray()
    for s in samples:
        v = max(-1.0, min(1.0, s))
        pcm += struct.pack("<h", int(v * 32767))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def _get_wav_bytes() -> bytes:
    global _wav_bytes
    if _wav_bytes is None:
        _wav_bytes = _build_chime_wav()
    return _wav_bytes


def _ensure_wav_file() -> str:
    """把合成的 WAV 落到临时文件并返回路径（Windows 只能异步播放文件）。"""
    global _wav_path
    if _wav_path and os.path.exists(_wav_path):
        return _wav_path
    path = os.path.join(tempfile.gettempdir(),
                        f"chongshi_finish_chime_{os.getpid()}.wav")
    with open(path, "wb") as f:
        f.write(_get_wav_bytes())
    _wav_path = path
    return path


def play_finished_sound():
    """播放「任务自动结束/完成」提示音（带去抖，失败时静默不影响执行流程）。"""
    global _last_played
    try:
        if not Settings.get_notify_config().get("command_sound_enabled", True):
            return
    except Exception:
        pass
    now = time.monotonic()
    with _lock:
        if now - _last_played < _DEBOUNCE_SECONDS:
            return
        _last_played = now

    if sys.platform == "win32":
        try:
            import winsound
            winsound.PlaySound(_ensure_wav_file(),
                               winsound.SND_FILENAME | winsound.SND_ASYNC)
            return
        except Exception:
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
                return
            except Exception:
                pass

    try:
        from PyQt6.QtWidgets import QApplication
        QApplication.beep()
    except Exception:
        pass
