## 派遣子任务（dispatch）
只有以下条件全部满足时才使用 dispatch：
· 与本切片弱相关、本 step 不依赖其结果；
· 需要另一个角色在独立上下文中处理；
· 结果不要求本 step 等待（dispatch 非阻塞、不阻塞本 step）。
派遣 = 在来源 task 下新建非阻塞 child task；目标角色在独立上下文处理；submit 即 done；不推进 workflow。
不适用：workflow 已排定的产出（按协作方式选择 Q1 处理）、本 step 验收依赖的工作、同 task 同切片复核/追问、一句话澄清。
写法：`anvil task dispatch $ANVIL_TASK_ID --to <角色> --cycle-id <当前迭代> "请求"`。写清问题/目标、范围、期望产出、验收标准、证据路径；不要复制来源任务原始对话。目标必须是本任务参与者或 workflow 步骤角色；没有合适角色 → @cindy 提议。
派遣后继续本 step，不要等待。回切仅在原切片仍 running 时尝试；切片结束后结果留在子任务。
