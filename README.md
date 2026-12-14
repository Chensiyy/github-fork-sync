# GitHub Fork Sync

用一个 GitHub Actions 工作流管理同一账号下的公开 Fork。程序默认跟踪登记时上游的默认分支。你的 Fork 缺少对应分支时，程序会从上游提交创建同名分支。已有分支只允许快进，不强推、不删除，也不切换默认分支。

原仓库转私有、被删除、归档或改由其他 Fork 接替时，程序会跳过该仓库，保留已有登记。上游正常提交的文件删除仍会随代码同步。需要保留特定版本时，请另外备份。

## 首次启用

1. 在默认分支打开 **Actions → Fork sync → Run workflow**，选择 `preview`。打开运行结果的 **Summary**，核对 Fork、上游、分支和预计更新。这一步不需要个人令牌。
2. 如果只想同步部分仓库，先把完整仓库名填入 [config.json](config.json) 的 `include`，提交后重新预览。首次登记只能看到 GitHub 当前给出的上游。原作者若早已删除仓库，请先排除已经改指其他上游的项目。
3. 选择 `register` 运行一次。工作流用当前仓库的 `GITHUB_TOKEN` 将新发现的对应关系提交到 [forks.json](forks.json)，不会改动任何 Fork。已有登记保持原样。检查这次提交中的仓库名、ID 和分支。
4. [创建细粒度个人访问令牌](https://github.com/settings/personal-access-tokens/new)。资源所有者选自己的账号，仓库范围选 **Only select repositories**，仅勾选要更新的 Fork。授予 **Contents → Read and write**，保留默认的 Metadata 读取权限。建议设置有效期。无需给这个令牌勾选管理仓库。
5. 在管理仓库的 **Settings → Secrets and variables → Actions → Secrets** 新建 `FORK_SYNC_TOKEN`，将令牌填入。不要写进仓库文件、Variables 或运行参数。
6. 回到 **Fork sync**，选 `sync` 执行一次真实更新。核对结果后，到 **Settings → Secrets and variables → Actions → Variables** 新建仓库变量 `SYNC_ENABLED`，值填 `true`。

**新增 Fork** 会在下一轮被发现。默认先显示“未登记”，手动运行 `register` 即可追加。若希望自动登记，另设仓库变量 `AUTO_REGISTER=true`。定时任务发现新仓库的当轮只登记，下一轮才会尝试同步。使用指定仓库范围的令牌时，还需将新 Fork 加入令牌授权范围。

## 每日同步与补偿

设置 `SYNC_ENABLED=true` 后，工作流计划在北京时间每天 **08:17** 首次同步。若 GitHub 漏发任务或同步失败，**11:37、15:23、21:43** 还有三次机会。当天同步成功后，后续任务只检查运行记录。打开 Summary 可以看到跳过原因和成功记录的链接。

- 手动 `sync` 与定时任务共用每天一次的限额，按同步步骤完成时的北京时间归属日期。当天已成功时，再手动选 `sync` 也会跳过。`preview` 和 `register` 随时可以执行。
- 完成同步检查且没有报错就算成功，即使所有仓库都已是最新。若部分仓库更新成功、其他仓库报错，下一轮会重新检查，已是最新的分支不会重复写入。
- 工作流串行执行，用自带的 `GITHUB_TOKEN` 读取本仓库 Actions 历史，只认 `Sync registered forks` 步骤的成功记录。请保留当天的运行记录。历史查询失败时，本轮停止，下次再查。无需给个人令牌增加 Actions 权限，也不会为每日计数提交文件。

删除 `SYNC_ENABLED` 或改为 `false` 可暂停定时同步。GitHub 可能延迟或遗漏[定时任务](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。如果当天四次都没有执行，可以手动运行 `sync`。公开管理仓库连续 60 天没有仓库活动时，GitHub 可能停用定时任务，可在 Actions 页面重新启用。

## 选择仓库和分支

[config.json](config.json) 已排除 `Chensiyy/claude-code`。要多排除一个仓库，在 `exclude` 数组中追加完整仓库名，保留原有条目。已登记的仓库被排除后，程序保留登记信息，跳过预览、登记和更新。本地工具读取同一份配置。

### 当前的分支安排

| Fork | 保留的分支 | 自动更新的分支 |
| --- | --- | --- |
| `Chensiyy/cocos2d-x` | `v3` 继续作为默认分支，单独列入保护名单 | `v4` 跟踪 `cocos2d/cocos2d-x` 的 `v4` |
| `Chensiyy/TrendRadar` | `master` 继续作为默认分支 | `mirror/master` 跟踪 `sansan0/TrendRadar` 的 `master` |

### 发生分歧时

如果你和上游各有独立提交，程序保留原分支，在你的 Fork 里新建 `mirror/原分支名`。例如上游的 `master` 会对应 `mirror/master`。创建成功后，[forks.json](forks.json) 的 `mirrors` 列表会登记源分支名 `master`。以后只快进镜像，即使原分支后来可以快进也不再改动它。

如果同名镜像已经存在但没有登记，程序会跳过，避免接管个人分支。已登记的镜像被删除、领先或再次出现分歧时，程序也会保留现状，不会生成多层镜像。若创建成功但登记提交失败，先核对分支来源和提交号，再决定是否将源分支名补入该 Fork 的 `mirrors` 列表。

### 配置示例

下面的示例只选择两个 Fork。第一个跟随登记时的默认分支，第二个跟随两个指定分支。把示例名称换成 GitHub 显示的完整名称，大小写保持一致。

```json
{
  "include": ["me/project-a", "me/project-b"],
  "exclude": ["Chensiyy/claude-code"],
  "protected_branches": ["custom", "test/acceptance"],
  "protected_by_repo": {
    "Chensiyy/cocos2d-x": ["v3"]
  },
  "branches": {
    "me/project-b": ["main", "release/1"]
  }
}
```

| 设置 | 规则 |
| --- | --- |
| `include` | 空数组表示检查管理仓库所属账号的所有公开 Fork。 |
| `exclude` | 按完整仓库名匹配，忽略大小写，优先于 `include`。 |
| `protected_branches` | 全局跳过这些分支，即使明确列入 `branches` 也不会更新。 |
| `protected_by_repo` | 按 Fork 添加保护分支。即使选中了这些分支，也会跳过。 |
| `branches` | 按 Fork 指定上游分支列表，替换默认选择。缺少目标分支时会新建。填源分支名，`mirror/` 前缀由程序管理。 |

## 如何处理异常

- **上游已更换或改名**。程序核验 Fork、上游及双方所有者的数字 ID 和仓库全名，不会自动重绑。请先核实新地址和所有权。确实要重新登记时，先暂停定时任务，手动删除 `forks.json` 中对应的一项，提交后重新预览、登记。单纯想停用时，使用 `exclude` 即可。
- **分支领先或上游分支不存在**。保留现状。上游更改默认分支后，程序仍跟随登记时的分支，可以通过 `branches` 改选。若你希望删除本来在同步的普通分支，请先将它列入保护名单，避免下次被重新创建。
- **403、422 或写入失败**。检查令牌有效期、已授权仓库和分支保护规则。若上游提交修改了 `.github/workflows/`，GitHub 可能要求额外的 Workflows 写权限。先审查这些工作流和目标仓库的 Actions 设置，再决定是否授权。令牌推送可能触发目标仓库的工作流。
- **登记失败**。确认管理仓库允许 Actions 写入默认分支，且运行期间没有其他提交修改登记表。默认分支要求 PR 时，直接登记提交可能被拒绝。
- **公开范围**。公开管理仓库的登记表和 Actions 报告也可公开查看。程序只管理公开 Fork，不同步私有仓库、标签、Release 附件、Issues 或 Wiki。

## 可选的电脑端更新

云端工作流只更新 GitHub。电脑端另需 Git、Python 3.11 或更新版本，以及本管理仓库的最新副本。下面的命令在管理仓库根目录运行，将示例路径替换为要更新的本地 Fork 根目录，可同时指定多个目录。

```powershell
git pull --ff-only
python local_sync.py "C:\Projects\project-a"
python local_sync.py --apply "C:\Projects\project-a"
```

第二行仅对比当前提交和 GitHub 上 Fork 的提交。第三行才会下载代码，检查能否快进并更新当前分支。脚本按 `origin` 识别已登记的 GitHub 仓库，使用公开 API 核对上游，下载走本机 Git 已配置的凭据。未提交改动、进行中的 Git 操作、受保护分支或历史分歧都会阻止更新。脚本不切换分支，不推送，不遍历其他目录。运行时请避免同时操作同一个工作树。

## 离线测试

运行 `python -m unittest discover -s tests -v`。测试用模拟响应验证 GitHub API 调用，并在临时目录创建 Git 仓库验证本地更新。无需第三方 Python 包、账号或令牌。

实现依据见 GitHub 的 [Fork 关系变更规则](https://docs.github.com/en/pull-requests/reference/forks)、[更新分支引用](https://docs.github.com/en/rest/git/refs#update-a-reference)、[定时工作流](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) 和 [GITHUB_TOKEN 权限](https://docs.github.com/en/actions/concepts/security/github_token)。
