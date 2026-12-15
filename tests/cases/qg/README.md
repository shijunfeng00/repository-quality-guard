# QG 行为测试

统一使用 RQGTest 执行：

```bash
python -m rqgtest.run
```

每种具备 QG 规则的语言各有一个 TestCase，并批量扫描该语言的源码项目。Oracle 只比较最终 Finding 中的 QG 规则编号：应触发的规则必须出现，不应触发的规则不得出现；不检查触发原因、证据细节或任何内部实现。

优先采用真实项目和历史缺陷。缺少真实样本时才使用最小复现。Graph、Bifrost 和 RQGTest 的内部测试由各自项目维护。
