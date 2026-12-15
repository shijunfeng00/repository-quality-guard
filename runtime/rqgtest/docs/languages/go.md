# Go · Case 和原生调度

Go SDK 当前是开发模块，不存在已经发行的远程固定版本。接口类型为 `Case[I,O]` / `StatefulCase[S,I,O]`，必须嵌入标准 `TestCase[I,O]` / `StatefulTestCase[S,I,O]` 根类型；不能直接使用普通 `TestXxx` 代替 Case。

受控执行：`rqgtest.Run`、`RunStateful`、`RunWithLimit`、`RunStream`；通过 `rqgtest.Dispatch(t, rqgtest.Normal(...), rqgtest.Stateful(...))` 接入 Go 官方测试调度，`go test -run` 可选择 Case。

当前跨语言结果可由 `ToResultV1(batch, caseID, target, realSourcePath)` 输出，源码 SHA256 从真实文件读取。参见 [`go/README.md`](../../go/README.md) 和 [`go/testing_adapter_test.go`](../../go/testing_adapter_test.go)，不要假设 `go get` 公网安装已发布。
