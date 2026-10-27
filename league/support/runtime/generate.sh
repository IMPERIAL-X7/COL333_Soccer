#!/bin/sh
RUNTIME_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) || exit 1
cd "$RUNTIME_DIR" || exit 1
python3 -m grpc_tools.protoc -I./idl --python_out=./ --pyi_out=./ --grpc_python_out=./ ./idl/*.proto
