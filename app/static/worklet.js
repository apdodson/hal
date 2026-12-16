// AudioWorklet: taps mic frames to the main thread (post Float32Array with
// .sampleRate attached via a plain object wrapper).
class TapProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const input = inputs[0];
    if (input && input[0] && input[0].length) {
      // copy + attach context sample rate for robust downsample client-side
      const ch = input[0];
      const wrapper = { sr: sampleRate, data: new Float32Array(ch) };
      this.port.postMessage(wrapper);
    }
    return true;
  }
}
registerProcessor("tap", TapProcessor);
