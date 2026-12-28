"""Qt Multimedia によるプレビュー専用の音声接続。"""

from array import array
from io import BytesIO
from pathlib import Path
import struct
import sys
import wave

from PySide6.QtCore import QBuffer, QIODevice, QObject, QUrl
from PySide6.QtMultimedia import QAudioDecoder, QAudioFormat, QAudioOutput, QMediaPlayer


def _loop_range(path):
    """書き出し済みのサンプル単位のループ範囲をミリ秒で返す。"""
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
                    return tuple(round(point * 1000 / rate) for point in points)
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
                        return round(start * 1000 / rate), round((start + length) * 1000 / rate)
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


class _Voice(QObject):
    def __init__(self, parent, path, data, finished, failed):
        super().__init__(parent)
        self.data = data
        self.finished = finished
        self.failed = failed
        self.path = Path(path)
        self.loop = _loop_range(self.path) if data["loop"] else None
        self.output = QAudioOutput(self)
        self.set_gain(data["gain"])
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.output)
        self.player.setPlaybackRate(data["pitch"])
        self.player.setPitchCompensation(False)
        self.player.errorOccurred.connect(lambda error, text: self._failed(text or str(error)))
        self.player.positionChanged.connect(self._position)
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
        if self.data["loop"] and self.loop is None:
            self.player.setLoops(QMediaPlayer.Loops.Infinite)
        if self.data["pan"]:
            output_format = QAudioFormat()
            output_format.setChannelCount(2)
            output_format.setSampleRate(44100)
            output_format.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            self.decoder = QAudioDecoder(self)
            self.decoder.setAudioFormat(output_format)
            self.decoder.bufferReady.connect(self._decode)
            self.decoder.finished.connect(self._decoded)
            self.decoder.error.connect(lambda error: self._failed(self.decoder.errorString() or str(error)))
            self.decoder.setSource(QUrl.fromLocalFile(str(self.path)))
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

    def _position(self, position):
        if not self.closed and self.loop and position >= self.loop[1] and self.player.isSeekable():
            self.player.setPosition(self.loop[0])

    def _status(self, status):
        if not self.closed and status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self.data["loop"]:
                self.player.setPosition(self.loop[0] if self.loop else 0)
                self.player.play()
            else:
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
        """data は、loop、volume、gain、pitch（既定 1）、pan（既定 0）を持つ。"""
        voice = _Voice(self, path, {"pitch": 1, "pan": 0, **data}, finished, failed)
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
