# -*- coding: utf-8 -*-
"""
配置读写层
==========
- litellm_config.yaml：model_list / litellm_settings.fallbacks 的增删改（ruamel.yaml 保留注释）
- start_litellm.ps1：$env:XXX 形式 Key 的增删改（读写 UTF-8 BOM，兼容 PowerShell 5.1）
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

ENV_LINE_RE = re.compile(r'^(\s*)(\$env:)(\w+)(\s*=\s*\")([^\"]*)(\")(.*)$')

MASTER_KEY_ENV = "LITELLM_MASTER_KEY"


class ConfigError(Exception):
    """配置读写失败。"""


class ConfigStore:
    def __init__(self, config_path: Path, ps1_path: Path) -> None:
        self.config_path = config_path
        self.ps1_path = ps1_path
        self.yaml = YAML()
        self.yaml.preserve_quotes = True
        self.yaml.indent(mapping=2, sequence=4, offset=2)

    @staticmethod
    def _read_ps1_lines(path: Path) -> list[str]:
        """读取 ps1 为逻辑行，去掉可能的 \\r 残留。

        Path.read_text 在 Windows 下会做通用换行转换（\\r\\n -> \\n），
        但文件若已被写坏成 \\r\\r\\n，会残留单个 \\r，这里统一清掉。
        """
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        return [line.rstrip("\r") for line in text.split("\n")]

    @staticmethod
    def _write_ps1_lines(path: Path, lines: list[str]) -> None:
        """以 UTF-8 BOM + 纯 CRLF 写回 ps1。

        必须用 newline="" 禁止 Python 在 Windows 下二次替换 \\n，
        否则手动拼接的 \\r\\n 会变成 \\r\\r\\n。
        """
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            fh.write("\r\n".join(lines) + "\r\n")

    # ------------------------------------------------------------------ #
    # 文件级
    # ------------------------------------------------------------------ #
    @staticmethod
    def _backup(path: Path) -> Path | None:
        bak = path.with_name(path.name + ".bak")
        if path.exists() and not bak.exists():
            shutil.copy2(path, bak)
            return bak
        return None

    def file_state(self) -> tuple:
        """返回两个配置文件的 (mtime_ns, size) 签名，用于检测外部修改。"""
        def one(p: Path) -> tuple[int, int]:
            try:
                st = p.stat()
                return (st.st_mtime_ns, st.st_size)
            except OSError:
                return (0, 0)
        return (one(self.config_path), one(self.ps1_path))

    def load(self) -> CommentedMap:
        if not self.config_path.exists():
            raise ConfigError(f"找不到配置文件：{self.config_path}")
        try:
            data = self.yaml.load(self.config_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise ConfigError(f"YAML 解析失败：{exc}") from exc
        if not isinstance(data, CommentedMap):
            raise ConfigError("YAML 顶层结构不是映射，无法安全编辑")
        return data

    def save(self, data: CommentedMap) -> None:
        """写回 YAML（保留注释），并清理 ruamel 在注释后产生的多余空行。"""
        self._backup(self.config_path)
        tmp = self.config_path.with_name(self.config_path.name + ".tmp")
        try:
            with tmp.open("w", encoding="utf-8", newline="\n") as fh:
                self.yaml.dump(data, fh)
            text = tmp.read_text(encoding="utf-8")
            text = re.sub(r"(#[^\n]*\n)\n(\s*-\s+model_name:)", r"\1\2", text)
            text = re.sub(r"(#[^\n]*\n)\n(\s+api_base:)", r"\1\2", text)
            self.config_path.write_text(text, encoding="utf-8")
        finally:
            if tmp.exists():
                tmp.unlink()

    # ------------------------------------------------------------------ #
    # 模型
    # ------------------------------------------------------------------ #
    @staticmethod
    def models(data: CommentedMap) -> CommentedSeq:
        lst = data.get("model_list")
        if not isinstance(lst, CommentedSeq):
            lst = CommentedSeq()
            data["model_list"] = lst
        return lst

    @staticmethod
    def model_info(model: Any) -> dict[str, str]:
        params = model.get("litellm_params") or {}
        return {
            "model_name": str(model.get("model_name") or ""),
            "model": str(params.get("model") or ""),
            "api_base": str(params.get("api_base") or ""),
            "api_key": str(params.get("api_key") or ""),
        }

    def add_model(self, data: CommentedMap, info: dict[str, str]) -> None:
        name = info["model_name"].strip()
        if not name:
            raise ConfigError("模型名称不能为空")
        if any(str(m.get("model_name")) == name for m in self.models(data)):
            raise ConfigError(f"模型名称已存在：{name}")
        model = CommentedMap()
        model["model_name"] = name
        params = CommentedMap()
        params["model"] = info["model"].strip()
        params["api_base"] = info["api_base"].strip()
        params["api_key"] = info["api_key"].strip()
        model["litellm_params"] = params
        self.models(data).append(model)

    def update_model(self, data: CommentedMap, index: int, info: dict[str, str]) -> None:
        models = self.models(data)
        if not (0 <= index < len(models)):
            raise ConfigError("模型索引无效")
        old_name = str(models[index].get("model_name") or "")
        new_name = info["model_name"].strip()
        if not new_name:
            raise ConfigError("模型名称不能为空")
        if any(i != index and str(m.get("model_name")) == new_name
               for i, m in enumerate(models)):
            raise ConfigError(f"模型名称已存在：{new_name}")

        models[index]["model_name"] = new_name
        params = models[index].get("litellm_params")
        if not isinstance(params, CommentedMap):
            params = CommentedMap()
            models[index]["litellm_params"] = params
        params["model"] = info["model"].strip()
        params["api_base"] = info["api_base"].strip()
        params["api_key"] = info["api_key"].strip()

        if old_name and old_name != new_name:
            self._rename_in_fallbacks(data, old_name, new_name)

    def delete_model(self, data: CommentedMap, index: int) -> str:
        models = self.models(data)
        if not (0 <= index < len(models)):
            raise ConfigError("模型索引无效")
        name = str(models[index].get("model_name") or "")
        del models[index]
        if name:
            self._remove_from_fallbacks(data, name)
        return name

    # ------------------------------------------------------------------ #
    # Fallbacks
    # ------------------------------------------------------------------ #
    @staticmethod
    def fallbacks(data: CommentedMap) -> CommentedSeq:
        settings = data.get("litellm_settings")
        if not isinstance(settings, CommentedMap):
            settings = CommentedMap()
            data["litellm_settings"] = settings
        fb = settings.get("fallbacks")
        if not isinstance(fb, CommentedSeq):
            fb = CommentedSeq()
            settings["fallbacks"] = fb
        return fb

    @staticmethod
    def fallback_entries(data: CommentedMap) -> list[tuple[str, list[str]]]:
        entries: list[tuple[str, list[str]]] = []
        for rule in ConfigStore.fallbacks(data):
            if not isinstance(rule, CommentedMap) or len(rule) != 1:
                continue
            primary, alternatives = next(iter(rule.items()))
            entries.append((str(primary), [str(a) for a in (alternatives or [])]))
        return entries

    def set_fallbacks(self, data: CommentedMap, entries: list[tuple[str, list[str]]]) -> None:
        fb = CommentedSeq()
        for primary, alternatives in entries:
            if not primary.strip():
                continue
            rule = CommentedMap()
            rule[primary.strip()] = CommentedSeq([a for a in alternatives if a.strip()])
            fb.append(rule)
        settings = data.get("litellm_settings")
        if not isinstance(settings, CommentedMap):
            settings = CommentedMap()
            data["litellm_settings"] = settings
        settings["fallbacks"] = fb

    @staticmethod
    def _rename_in_fallbacks(data: CommentedMap, old: str, new: str) -> None:
        for rule in ConfigStore.fallbacks(data):
            if not isinstance(rule, CommentedMap):
                continue
            for primary, alternatives in list(rule.items()):
                if str(primary) == old:
                    del rule[primary]
                    rule[new] = alternatives
                if isinstance(alternatives, CommentedSeq):
                    for i, alt in enumerate(alternatives):
                        if str(alt) == old:
                            alternatives[i] = new

    @staticmethod
    def _remove_from_fallbacks(data: CommentedMap, name: str) -> None:
        fb = ConfigStore.fallbacks(data)
        for rule in list(fb):
            if not isinstance(rule, CommentedMap):
                continue
            for primary, alternatives in list(rule.items()):
                if str(primary) == name:
                    fb.remove(rule)
                    continue
                if isinstance(alternatives, CommentedSeq):
                    for alt in list(alternatives):
                        if str(alt) == name:
                            alternatives.remove(alt)

    # ------------------------------------------------------------------ #
    # Key（PowerShell）
    # ------------------------------------------------------------------ #
    def keys(self) -> dict[str, str]:
        result: dict[str, str] = {}
        if not self.ps1_path.exists():
            return result
        for line in self._read_ps1_lines(self.ps1_path):
            m = ENV_LINE_RE.match(line)
            if m:
                result[m.group(3)] = m.group(5)
        return result

    def get_port(self) -> int:
        """读取启动脚本中的 $Port，缺省 4000。"""
        if not self.ps1_path.exists():
            return 4000
        m = re.search(r"^\s*\$Port\s*=\s*(\d+)", "\n".join(self._read_ps1_lines(self.ps1_path)), re.M)
        if not m:
            return 4000
        try:
            value = int(m.group(1))
        except ValueError:
            return 4000
        return value if 1 <= value <= 65535 else 4000

    def set_port(self, value: int) -> None:
        """设置启动脚本的 $Port（保留脚本其余行、BOM 与备份）。"""
        if not self.ps1_path.exists():
            raise ConfigError(f"找不到启动脚本：{self.ps1_path}")
        if not isinstance(value, int) or not (1 <= value <= 65535):
            raise ConfigError("端口必须是 1-65535 之间的整数")
        lines = self._read_ps1_lines(self.ps1_path)
        out: list[str] = []
        replaced = False
        for line in lines:
            if re.match(r"^\s*\$Port\s*=", line):
                if not replaced:
                    out.append(f"$Port = {value}")
                    replaced = True
                continue
            out.append(line)
        if not replaced:
            # 插在第一个 $env: 行之前，保持脚本顶部配置区结构
            for i, line in enumerate(out):
                if ENV_LINE_RE.match(line):
                    out.insert(i, f"$Port = {value}")
                    replaced = True
                    break
        if not replaced:
            out.insert(0, f"$Port = {value}")
        self._backup(self.ps1_path)
        self._write_ps1_lines(self.ps1_path, out)

    def get_master_key(self) -> str:
        """读取 LiteLLM Proxy 的 master key（客户端访问代理端口时用它鉴权）。"""
        return self.keys().get(MASTER_KEY_ENV, "")

    def set_master_key(self, value: str) -> None:
        """设置 master key；为空时回退到默认值，避免服务因无 key 拒绝启动。"""
        keys = self.keys()
        keys[MASTER_KEY_ENV] = value.strip() or "sk-local-litellm"
        self.set_keys(keys)

    def set_keys(self, values: dict[str, str], order: list[str] | None = None) -> None:
        """完整替换 ps1 中的 Key 集合（支持增删），保留脚本其余行。

        保护：master key 与 PYTHONUTF8 是服务启动必需项，缺了会被自动补回，
        防止用户误删后 LiteLLM 再次拒绝启动。
        """
        if not self.ps1_path.exists():
            raise ConfigError(f"找不到启动脚本：{self.ps1_path}")
        merged = dict(values)
        current = self.keys()
        for required in (MASTER_KEY_ENV, "PYTHONUTF8"):
            if required not in merged:
                if required in current:
                    merged[required] = current[required]
                elif required == MASTER_KEY_ENV:
                    merged[required] = "sk-local-litellm"
                else:
                    merged[required] = "1"
        lines = self._read_ps1_lines(self.ps1_path)
        names = order if order is not None else list(merged)
        new_block = [f'$env:{name} = "{merged[name]}"' for name in names]

        out: list[str] = []
        inserted = False
        for line in lines:
            if ENV_LINE_RE.match(line):
                if not inserted:
                    out.extend(new_block)
                    inserted = True
                continue
            out.append(line)
        if not inserted:
            out = new_block + [""] + out

        self._backup(self.ps1_path)
        # BOM：PowerShell 5.1 对无 BOM 的 UTF-8 脚本按 ANSI 解码会破坏中文
        self._write_ps1_lines(self.ps1_path, out)

    @staticmethod
    def _walk_strings(node: Any):
        if isinstance(node, dict):
            for key, value in list(node.items()):
                yield key, value
                yield from ConfigStore._walk_strings(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                yield from ConfigStore._walk_strings(item)

    def key_ref_count(self, data: CommentedMap, name: str) -> int:
        token = f"os.environ/{name}"
        return sum(1 for _, v in self._walk_strings(data)
                   if isinstance(v, str) and token in v)

    def rename_key_refs(self, data: CommentedMap, old: str, new: str) -> int:
        token = f"os.environ/{old}"
        return self._replace_refs(data, token, f"os.environ/{new}")

    def _replace_refs(self, node: Any, old_token: str, new_token: str) -> int:
        count = 0
        if isinstance(node, dict):
            for key in list(node.keys()):
                value = node[key]
                if isinstance(value, str) and old_token in value:
                    node[key] = value.replace(old_token, new_token)
                    count += 1
                else:
                    count += self._replace_refs(value, old_token, new_token)
        elif isinstance(node, list):
            for i, item in enumerate(node):
                if isinstance(item, str) and old_token in item:
                    node[i] = item.replace(old_token, new_token)
                    count += 1
                else:
                    count += self._replace_refs(item, old_token, new_token)
        return count

    def remove_key_refs(self, data: CommentedMap, name: str) -> int:
        """删除 Key 前清空 YAML 中对它的引用（调用方需先确认）。"""
        token = f"os.environ/{name}"
        n = 0
        # 直接从引用该 Key 的模型中移除，比留空字符串更安全
        for model in list(self.models(data)):
            params = model.get("litellm_params") or {}
            if isinstance(params, dict) and token in str(params.get("api_key", "")):
                self.models(data).remove(model)
                n += 1
        for rule in list(self.fallbacks(data)):
            if not isinstance(rule, dict):
                continue
            for primary, alternatives in list(rule.items()):
                if token in str(primary):
                    self.fallbacks(data).remove(rule)
                elif isinstance(alternatives, list):
                    for alt in list(alternatives):
                        if token in str(alt):
                            alternatives.remove(alt)
        return n
