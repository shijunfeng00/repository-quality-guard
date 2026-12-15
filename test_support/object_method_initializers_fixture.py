"""JS/TS 对象方法与解构 initializer 的独立源码夹具。"""

DEFINITIONS = (
    "export function createArtifactSink() { return 7; }\n"
    "export async function loadAgentRuntime(options) { return { runtime: options }; }\n"
)
OBJECT_BODY = (
    "  async loadAgent() {\n"
    "    const { runtime } = await loadAgentRuntime({ onArtifact: createArtifactSink() });\n"
    "    return runtime;\n"
    "  }\n"
)

