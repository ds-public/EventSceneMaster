"""Qt Multimedia によるプレビュー専用の音声接続。"""

from array import array
from io import BytesIO
from pathlib import Path
import struct
import sys
import wave

from PySide6.QtCore import QBuffer, QIODevice, QObject, QUrl
from PySide6.QtMultimedia import QAudio, QAudioDecoder, QAudioFormat, QAudioOutput, QAudioSink, QMediaDevices, QMediaPlayer

# 1 フレーム（左右の 16 ビット）のバイト数
FRAME = 4
# 出力側に先に渡しておく秒数。画面の処理が長引いても、この間は途切れない
AHEAD = .5


def _loop_range(path):
    """書き出し済みのループ範囲と、1 秒のサンプル数を (開始, 終了, サンプル数) で返す。なければ None。"""
    with path.open("rb") as stream:
        if path.suffix.lower() == ".wav":
            stream.seek(12)
            rate = None
            points = None
            while len(head := stream.read(8)) == 8:
                tag, size = struct.unpack("<4sI", head)
                end = stream.tell() + size + size % 2
                if tag == b"fmt " and size >= 8:
                    rate = struct.unpack("<HHI", stream.read(8))[2]
                if tag == b"smpl" and size >= 60:
                    values = struct.unpack("<15I", stream.read(60))
                    if values[7] and values[10] == 0:
                        points = values[11], values[12] + 1
                if rate and points and points[0] < points[1]:
                    return (*points, rate)
                stream.seek(end)
        else:
            packets = []
            packet = bytearray()
            while len(packets) < 2 and len(head := stream.read(27)) == 27 and head.startswith(b"OggS"):
                segments = stream.read(head[26])
                for size in segments:
                    packet.extend(stream.read(size))
                    if len(packet) > 1024 * 1024:
                        return None
                    if size < 255:
                        packets.append(bytes(packet))
                        packet.clear()
                    if len(packets) == 2:
                        break
            if len(packets) == 2 and packets[0].startswith(b"\x01vorbis") and packets[1].startswith(b"\x03vorbis"):
                try:
                    rate = struct.unpack_from("<I", packets[0], 12)[0]
                    comments = BytesIO(packets[1][7:])
                    vendor_size = struct.unpack("<I", comments.read(4))[0]
                    comments.seek(vendor_size, 1)
                    count = struct.unpack("<I", comments.read(4))[0]
                    values = {}
                    for _ in range(count):
                        length = struct.unpack("<I", comments.read(4))[0]
                        key, _, value = comments.read(length).partition(b"=")
                        if key.upper() in (b"LOOPSTART", b"LOOPLENGTH"):
                            values[key.upper()] = int(value)
                    start, length = values[b"LOOPSTART"], values[b"LOOPLENGTH"]
                    if rate and start >= 0 and length > 0:
                        return start, start + length, rate
                except (KeyError, ValueError, struct.error):
                    return None
    return None


def _panned(pcm, pan):
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    factors = 1 - max(0, pan), 1 + min(0, pan)
    for index, value in enumerate(samples):
        samples[index] = round(value * factors[index % 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def _stereo(rate):
    found = QAudioFormat()
    found.setChannelCount(2)
    found.setSampleRate(rate)
    found.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return found


def _decoder(parent, path, form, ready, finished, failed):
    """path を form の形に展開する QAudioDecoder。"""
    decoder = QAudioDecoder(parent)
    decoder.setAudioFormat(form)
    decoder.bufferReady.connect(ready)
    decoder.finished.connect(finished)
    decoder.error.connect(lambda error: failed(decoder.errorString() or str(error)))
    decoder.setSource(QUrl.fromLocalFile(str(path)))
    return decoder


class _LoopStream(QIODevice):
    """展開した音を、ループの終わりから始まりへ、サンプル単位でつないで渡し続ける。loop は (開始, 終了) のフレーム。"""

    def __init__(self, parent, loop):
        super().__init__(parent)
        self.pcm, self.place, self.complete = bytearray(), 0, False
        self.first, self.last = (point * FRAME for point in loop) if loop else (0, None)

    def finish(self):
        """すべて展開した。範囲がファイルに合わなければ、全体を繰り返す。"""
        self.complete = True
        if self.last is None or self.last > len(self.pcm):
            self.first, self.last = 0, len(self.pcm)

    def isSequential(self):
        return True

    def bytesAvailable(self):
        # 終わりはない。まだ展開していない間も、無音を渡せる
        return 1 << 20

    def readData(self, size):
        size -= size % FRAME
        found = bytearray()
        while len(found) < size:
            end = len(self.pcm) if self.last is None else min(self.last, len(self.pcm))
            part = self.pcm[self.place:min(end, self.place + size - len(found))]
            found += part
            self.place += len(part)
            if self.last and self.place >= self.last:
                self.place = self.first
            elif not part:
                found += bytes(size - len(found))
        return bytes(found)

    def writeData(self, data):
        return -1


class _LoopVoice(QObject):
    """繰り返す音（BGM）。頭出しで途切れないよう、先に展開した音を続けて送る。"""

    def __init__(self, parent, path, data, finished, failed):
        super().__init__(parent)
        self.data, self.gain, self.failed = data, data["gain"], failed
        self.closed = self.paused = False
        self.sink = None
        self.devices = QMediaDevices(self)
        self.device = QMediaDevices.defaultAudioOutput()
        loop = _loop_range(Path(path))
        rate = loop[2] if loop else 44100
        if not self.device.isNull() and not self.device.isFormatSupported(_stereo(rate)):
            rate = self.device.preferredFormat().sampleRate()
        self.format = _stereo(rate)
        self.stream = _LoopStream(self, [round(point * rate / loop[2]) for point in loop[:2]] if loop else None)
        self.stream.open(QIODevice.OpenModeFlag.ReadOnly)
        self.decoder = _decoder(self, path, self.format, self._decode, self._decoded, self._failed)
        self.devices.audioOutputsChanged.connect(self._device_changed)

    def play(self):
        self.decoder.start()

    def set_gain(self, gain):
        """フェードの途中の大きさ（0 から 1）を、指定した音量に掛ける。"""
        self.gain = gain
        if self.sink is not None:
            self.sink.setVolume(self.data["volume"] * gain)

    def set_paused(self, on):
        self.paused = on
        if self.sink is None:
            self._open()
        elif on:
            self.sink.suspend()
        else:
            self.sink.resume()

    def _decode(self):
        if self.closed:
            return
        buffer = self.decoder.read()
        if buffer.isValid():
            self.stream.pcm += bytes(buffer.constData())
            self._open()

    def _decoded(self):
        if self.closed:
            return
        self.stream.finish()
        if self.stream.pcm:
            self._open()
        else:
            self._failed("音声の中身がありません。")

    def _open(self):
        """出力側に渡す分がたまったら、鳴らし始める。残りは、鳴らしながら展開する。"""
        ready = self.stream.complete or len(self.stream.pcm) >= 2 * AHEAD * self.format.sampleRate() * FRAME
        if self.sink is not None or self.closed or self.paused or not ready or self.device.isNull():
            return
        self.sink = QAudioSink(self.device, self.format, self)
        self.sink.setBufferSize(int(AHEAD * self.format.sampleRate()) * FRAME)
        self.set_gain(self.gain)
        self.sink.stateChanged.connect(self._state)
        self.sink.start(self.stream)

    def _state(self, state):
        if state == QAudio.State.StoppedState and not self.closed and self.sink is not None and self.sink.error() != QAudio.Error.NoError:
            self._failed(f"音声を出力できません: {self.sink.error().name}")

    def _device_changed(self):
        """既定の出力先が変わったら、そちらで続きを鳴らす。"""
        found = QMediaDevices.defaultAudioOutput()
        if self.closed or found.id() == self.device.id():
            return
        self.device = found
        self._close()
        self._open()

    def _close(self):
        sink, self.sink = self.sink, None
        if sink is not None:
            sink.reset()
            sink.deleteLater()

    def _failed(self, message):
        if not self.closed:
            self.failed(message)

    def stop(self):
        self.closed = True
        self.decoder.stop()
        self.decoder.setSource(QUrl())
        self._close()
        self.deleteLater()


class _Voice(QObject):
    """1 回だけ鳴らす音。"""

    def __init__(self, parent, path, data, finished, failed):
        super().__init__(parent)
        self.data = data
        self.finished = finished
        self.failed = failed
        self.path = Path(path)
        self.output = QAudioOutput(self)
        self.set_gain(data["gain"])
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.output)
        self.player.setPlaybackRate(data["pitch"])
        self.player.setPitchCompensation(False)
        self.player.errorOccurred.connect(lambda error, text: self._failed(text or str(error)))
        self.player.mediaStatusChanged.connect(self._status)
        self.decoder = None
        self.buffer = None
        self.chunks = BytesIO()
        self.closed = self.paused = False

    def set_gain(self, gain):
        """フェードの途中の大きさ（0 から 1）を、指定した音量に掛ける。"""
        self.output.setVolume(self.data["volume"] * gain)

    def set_paused(self, on):
        self.paused = on
        # 左右の位置を変える音は、準備が終わってから鳴らす
        if self.decoder is None or self.buffer is not None:
            self.player.pause() if on else self.player.play()

    def play(self):
        if self.data["pan"]:
            self.decoder = _decoder(self, self.path, _stereo(44100), self._decode, self._decoded, self._failed)
            self.decoder.start()
        else:
            self.player.setSource(QUrl.fromLocalFile(str(self.path)))
            self.player.play()

    def _decode(self):
        if self.closed:
            return
        buffer = self.decoder.read()
        if not buffer.isValid():
            return
        if buffer.format() != self.decoder.audioFormat():
            self.failed("ステレオ PCM への変換に失敗しました。")
            return
        self.chunks.write(_panned(bytes(buffer.constData()), self.data["pan"]))

    def _failed(self, message):
        if not self.closed:
            self.failed(message)

    def _decoded(self):
        if self.closed:
            return
        wav = BytesIO()
        with wave.open(wav, "wb") as writer:
            writer.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
            writer.writeframes(self.chunks.getbuffer())
        self.chunks.close()
        self.buffer = QBuffer(self)
        self.buffer.setData(wav.getvalue())
        self.buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        self.player.setSourceDevice(self.buffer, QUrl.fromLocalFile("preview.wav"))
        if not self.paused:
            self.player.play()

    def _status(self, status):
        if not self.closed and status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.finished()

    def stop(self):
        self.closed = True
        if self.decoder is not None:
            self.decoder.stop()
            self.decoder.setSource(QUrl())
        self.player.stop()
        self.player.setSource(QUrl())
        self.player.setAudioOutput(None)
        self.chunks.close()
        self.deleteLater()


class QtAudio(QObject):
    """実行エンジンの音声イベントを同時再生可能な Qt 音声へ接続する。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.voices = {}

    def start(self, operation_id, path, data, finished, failed):
        """data は、loop、volume、gain、pitch（既定 1）、pan（既定 0）を持つ。pitch と pan は、繰り返す音では使わない。"""
        voice = (_LoopVoice if data["loop"] else _Voice)(self, path, {"pitch": 1, "pan": 0, **data}, finished, failed)
        self.voices[operation_id] = voice
        voice.play()

    def set_gain(self, operation_id, gain):
        if operation_id in self.voices:
            self.voices[operation_id].set_gain(gain)

    def set_paused(self, on):
        """鳴っているすべての音を、その場で止めるか、続ける。"""
        for voice in self.voices.values():
            voice.set_paused(on)

    def stop(self, operation_id):
        voice = self.voices.pop(operation_id, None)
        if voice is not None:
            voice.stop()
