"""装配层负责提示词、模型客户端、工具注册和每轮 Agent 的生命周期。

调用方先用 prompt.build_base_prompt 加载固定指令，再将 AgentOptions
传给 assemble.run_agent。每次执行刷新技能目录和记忆，结束后关闭本轮连接。
"""
