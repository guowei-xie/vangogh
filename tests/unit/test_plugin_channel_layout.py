"""CHANNEL_LAYOUT 必须与构建脚本的 case 分支对齐。

这条门禁是补一个被删掉的反馈回路：后台曾能触发构建，一次点击里既跑了
scripts/build_plugin_release.sh 又刷新了卡片，脚本改了目录名 / tarball 名，
卡片立刻显示「未构建」，当场暴露。2026-08 撤掉那个入口后，两份清单之间只剩
一条注释——脚本改名会让「插件包发放」页静默空掉，而那是发放客户端的唯一入口，
要等到某个分析师下载不到包才会被发现。

只断言「字面量在脚本里出现」而不解析 shell：脚本里这些值散在 build_one 的位置
实参里（见 build_plugin_release.sh 的各 target 分支），逐字包含足以抓住改名，
再精确就要在测试里重写一份 shell 解析器。
"""
from __future__ import annotations

import pathlib

import pytest

from vangogh.admin.services.plugin_build_svc import CHANNEL_LAYOUT

_SCRIPT = (
    pathlib.Path(__file__).resolve().parents[2] / "scripts" / "build_plugin_release.sh"
)


@pytest.fixture(scope="module")
def script_text() -> str:
    assert _SCRIPT.exists(), f"构建脚本缺失：{_SCRIPT}"
    return _SCRIPT.read_text(encoding="utf-8")


def test_script_exists_and_accepts_every_channel(script_text: str):
    """每个 channel 名都必须是脚本认的 target（脚本 L18 的白名单 case）。"""
    for channel in CHANNEL_LAYOUT:
        assert channel in script_text, (
            f"channel={channel!r} 在 {_SCRIPT.name} 里找不到——"
            "要么脚本改了 target 名，要么 CHANNEL_LAYOUT 多了一个渠道"
        )


@pytest.mark.parametrize("channel", sorted(CHANNEL_LAYOUT))
@pytest.mark.parametrize(
    "key", ["channel_dir", "latest_filename", "install_doc_filename"]
)
def test_layout_literal_appears_in_script(channel: str, key: str, script_text: str):
    """产物布局的每个字面量都要在脚本里逐字出现。

    对不上时后台不会报错，只会永远显示「未构建」——所以这里报错。
    """
    value = CHANNEL_LAYOUT[channel][key]
    assert value in script_text, (
        f"{channel}.{key} = {value!r} 在 {_SCRIPT.name} 里找不到："
        "两边改名没同步，「插件包发放」页会静默显示未构建"
    )


def test_layout_keys_are_exactly_the_documented_three():
    """布局字段集合固定；新增字段必须同时想清楚脚本那边谁产出它。"""
    for channel, layout in CHANNEL_LAYOUT.items():
        assert set(layout) == {
            "channel_dir",
            "latest_filename",
            "install_doc_filename",
        }, f"{channel} 的布局字段集合变了：{sorted(layout)}"


def test_all_target_builds_every_channel(script_text: str):
    """``all`` 必须覆盖后台登记的每个渠道。

    两套插件共用 plugins/_shared：rollout 只跑 ``all``，漏掉某个渠道时，改了共用脚本
    只会发出一套，另一套静默停在旧版。
    """
    import re

    for channel in CHANNEL_LAYOUT:
        pattern = r'if \[\[ "\$TARGET" == "' + re.escape(channel) + r'"(?P<rest>[^\]]*)\]\]'
        guard = re.search(pattern, script_text)
        assert guard, f"找不到 {channel} 的构建分支"
        assert '"all"' in guard.group("rest"), f"{channel} 没有包含在 all 里"
