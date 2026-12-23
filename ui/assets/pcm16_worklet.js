class PCM16CaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const targetRate = options.processorOptions?.targetSampleRate || 16000;
    this.sampleStep = sampleRate / targetRate;
    this.filterAlpha = Math.min(1, 1 - Math.exp((-2 * Math.PI * 7000) / sampleRate));
    this.filteredSample = 0;
    this.previousSample = 0;
    this.inputFrame = 0;
    this.nextOutputFrame = 0;
    this.outputBuffer = new Float32Array(1600);
    this.outputOffset = 0;
    this.port.onmessage = (event) => {
      if (event.data?.type !== "clear") return;
      this.outputBuffer.fill(0);
      this.outputOffset = 0;
      this.filteredSample = 0;
      this.previousSample = 0;
      this.port.postMessage({ type: "cleared" });
    };
  }

  pushSample(value) {
    this.outputBuffer[this.outputOffset] = value;
    this.outputOffset += 1;
    if (this.outputOffset !== this.outputBuffer.length) return;

    let power = 0;
    for (const sample of this.outputBuffer) power += sample * sample;
    const samples = this.outputBuffer;
    const rms = Math.sqrt(power / samples.length);
    this.outputBuffer = new Float32Array(1600);
    this.outputOffset = 0;
    this.port.postMessage({ samples, rms }, [samples.buffer]);
  }

  process(inputs, outputs) {
    const channels = inputs[0];
    const output = outputs[0];
    for (const channel of output) channel.fill(0);
    if (!channels?.length || !channels[0]?.length) return true;

    const frames = channels[0].length;
    for (let frame = 0; frame < frames; frame += 1) {
      let mono = 0;
      for (const channel of channels) mono += channel[frame] || 0;
      mono /= channels.length;
      this.filteredSample += this.filterAlpha * (mono - this.filteredSample);

      if (this.inputFrame === 0) {
        this.previousSample = this.filteredSample;
        while (this.nextOutputFrame <= 0) {
          this.pushSample(this.filteredSample);
          this.nextOutputFrame += this.sampleStep;
        }
      } else {
        const leftFrame = this.inputFrame - 1;
        while (this.nextOutputFrame <= this.inputFrame) {
          const fraction = Math.max(0, Math.min(1, this.nextOutputFrame - leftFrame));
          const sample = this.previousSample + (this.filteredSample - this.previousSample) * fraction;
          this.pushSample(sample);
          this.nextOutputFrame += this.sampleStep;
        }
        this.previousSample = this.filteredSample;
      }
      this.inputFrame += 1;
    }
    return true;
  }
}

registerProcessor("pcm16-capture", PCM16CaptureProcessor);
