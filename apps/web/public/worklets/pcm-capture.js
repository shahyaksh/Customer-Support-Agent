// AudioWorklet: microphone → 16 kHz mono linear16 PCM, posted to the main thread in 20 ms frames.
// Runs on the audio rendering thread. `sampleRate` is the AudioContext's rate (usually 44.1 or 48 kHz).
// Each output sample averages the input samples it covers: a box filter, which is enough anti-aliasing for speech
// recognition and keeps the worklet allocation-free in the steady state.
class PcmCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.targetRate = options?.processorOptions?.targetRate ?? 16000;
    this.ratio = sampleRate / this.targetRate;
    this.frameSamples = Math.round(this.targetRate / 50); // 20 ms
    this.frame = new Int16Array(this.frameSamples);
    this.filled = 0;
    this.sum = 0;
    this.count = 0;
    this.position = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    for (let i = 0; i < channel.length; i++) {
      this.sum += channel[i];
      this.count += 1;
      this.position += 1;
      if (this.position < this.ratio) continue;
      this.position -= this.ratio;
      const sample = Math.max(-1, Math.min(1, this.sum / this.count));
      this.frame[this.filled++] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      this.sum = 0;
      this.count = 0;
      if (this.filled === this.frameSamples) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Int16Array(this.frameSamples);
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("pcm-capture", PcmCapture);
