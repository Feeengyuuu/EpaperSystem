"""Offline conversion of Google's pinned MediaPipe Selfie Segmenter for portrait_model.

Usage: python tools/export_portrait_weights.py selfie_segmenter.tflite portrait.npz
Conversion only: NumPy, tflite==2.18.0, flatbuffers==25.12.19. See the asset notice.
"""

import argparse
from hashlib import sha256
from pathlib import Path

import numpy as np

SOURCE_SHA256 = "191ac9529ae506ee0beefa6b2c945a172dab9d07d1e802a290a4e4038226658b"


def convert(source, output):
    import tflite

    data = source.read_bytes()
    if sha256(data).hexdigest() != SOURCE_SHA256:
        raise ValueError("Expected the general float16 v1 model. The graph is version specific.")
    model = tflite.Model.GetRootAsModel(data, 0)
    graph = model.Subgraphs(0)
    constants = {}
    dimensions, values = [], []
    codes = tflite.BuiltinOperator
    for index in range(graph.OperatorsLength()):
        op = graph.Operators(index)
        code = model.OperatorCodes(op.OpcodeIndex()).BuiltinCode()
        if code == codes.DEQUANTIZE:
            tensor = graph.Tensors(op.Inputs(0))
            buffer = model.Buffers(tensor.Buffer()).DataAsNumpy()
            constants[op.Outputs(0)] = np.frombuffer(buffer, "<f2").reshape(tensor.ShapeAsNumpy())
        elif code in (codes.CONV_2D, codes.DEPTHWISE_CONV_2D, codes.CUSTOM):
            weights, bias = (constants[op.Inputs(i)] for i in (1, 2))
            dimensions.append((*weights.shape, bias.size))
            values.extend([weights.ravel(), bias])
    if len(dimensions) != 55:
        raise ValueError("Expected 55 convolution layers")
    np.savez_compressed(output, dimensions=np.asarray(dimensions, dtype="<i4"), values=np.concatenate(values))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    convert(args.source, args.output)
