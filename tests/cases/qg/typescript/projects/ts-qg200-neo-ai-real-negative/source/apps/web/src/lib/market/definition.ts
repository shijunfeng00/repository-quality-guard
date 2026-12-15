import { createHash } from "node:crypto";
import { validateCliSpec, type CliSpec } from "@/lib/connectors/cli-spec";

/**
 * 市场商品定义（definition_json）的契约与校验。
 *
 * 三品类共用 spec_version，但各自的 payload 不同：
 * - expert：整份专家 Markdown + 用户配置 Schema + 运行时策略
 * - skill：SKILL.md 正文与元数据
 * - connector：内置预设标识或自定义传输配置（凭据永不进定义）
 *
 * 定义是声明式的，不含可执行代码与秘密；运行时按它物化资源行。
 */

export const SPEC_VERSION = 1;

export const MARKET_KINDS = ["expert", "skill", "connector"] as const;
export type MarketKind = (typeof MARKET_KINDS)[number];

/** 用户配置字段声明：安装时按此生成表单。 */
export interface UserConfigField {
  key: string;
  label: string;
  type: "text" | "textarea" | "select" | "multiselect";
  required?: boolean;
  placeholder?: string;
  options?: string[];
  help?: string;
}

export interface ExpertDefinition {
  spec_version: number;
  markdown: string;
  user_config_schema?: UserConfigField[];
  /** 专家团成员快照：随包分发，安装时物化为团队成员（subagents 行）。 */
  members?: { name: string; markdown: string }[];
  runtime?: {
    mode: "agent";
    /** 预留：pi-codemode 编排开关，本期恒为 false（不启用沙箱执行）。 */
    codemode?: { enabled: boolean };
    max_turns?: number;
  };
}

export interface SkillDefinition {
  spec_version: number;
  skill: {
    name: string;
    description: string;
    /** SKILL.md 正文 */
    content: string;
    /** 可选：包内参考文件（路径 → 文本内容），随技能一起物化 */
    files?: Record<string, string>;
  };
}

/**
 * 连接器定义。两种运行时：
 * - mcp：内置预设（preset_key）或自定义 HTTP 端点。
 * - cli：命令行工具集，凭据与参数由运营在这里声明，安装时用户填值。
 *
 * 凭据永远是「声明 + 用户填值」两步：定义里只有字段名、说明、是否加密，
 * 不含任何真实值。这样市场分发的包本身可以公开。
 */
export interface ConnectorDefinition {
  spec_version: number;
  connector: {
    /** 运行时类型；缺省 mcp（兼容存量定义） */
    kind?: "mcp" | "cli";
    /** 内置预设标识（如 geek-rag）；与 transport/url 二选一 */
    preset_key?: string;
    transport: "stdio" | "http";
    url?: string;
    /** 鉴权方式；凭据在安装时由用户提供，不进定义 */
    auth?: { type: "none" | "bearer" | "header"; header?: string };
    /** MCP 连接器需要用户填写的环境变量（键名由发布者声明） */
    env_schema?: ConnectorValueField[];
    /** CLI 连接器定义（kind=cli 时必填） */
    cli?: CliSpec;
  };
}

/**
 * 连接器字段声明：运营上架时定义，用户安装时按此渲染表单。
 *
 * secret=true 的字段加密存储、永不回显；required=true 的字段安装时强制填写。
 * 这两个标记必须由发布者显式声明，运行时不会去猜哪些键是凭据。
 */
export interface ConnectorValueField {
  key: string;
  label: string;
  description?: string;
  required?: boolean;
  secret?: boolean;
  placeholder?: string;
  options?: string[];
  default?: string;
}

export type MarketDefinition = ExpertDefinition | SkillDefinition | ConnectorDefinition;

export type DefinitionResult<T> = { ok: true; value: T } | { ok: false; errors: string[] };

const MAX_MARKDOWN_LEN = 60_000;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 稳定序列化：对象键按字典序递归排序，保证同一语义内容得到同一哈希。 */
export function stableStringify(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value) ?? "null";
  if (Array.isArray(value)) return `[${value.map(stableStringify).join(",")}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, v]) => v !== undefined)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stableStringify(v)}`).join(",")}}`;
}

/** 定义内容哈希：用于发布去重与升级比对。 */
export function computeContentHash(definition: unknown): string {
  return createHash("sha256").update(stableStringify(definition)).digest("hex");
}

function parseUserConfigSchema(raw: unknown, errors: string[]): UserConfigField[] | undefined {
  if (raw === undefined || raw === null) return undefined;
  if (!Array.isArray(raw)) {
    errors.push("user_config_schema 必须是数组");
    return undefined;
  }
  const fields: UserConfigField[] = [];
  for (const [index, item] of raw.entries()) {
    if (!isRecord(item)) {
      errors.push(`user_config_schema[${index}] 必须是对象`);
      continue;
    }
    const key = typeof item.key === "string" ? item.key.trim() : "";
    const label = typeof item.label === "string" ? item.label.trim() : "";
    const type = item.type;
    if (!key) errors.push(`user_config_schema[${index}].key 不能为空`);
    if (!label) errors.push(`user_config_schema[${index}].label 不能为空`);
    if (type !== "text" && type !== "textarea" && type !== "select" && type !== "multiselect") {
      errors.push(`user_config_schema[${index}].type 必须是 text/textarea/select/multiselect`);
      continue;
    }
    const field: UserConfigField = { key, label, type };
    if (item.required === true) field.required = true;
    if (typeof item.placeholder === "string") field.placeholder = item.placeholder;
    if (typeof item.help === "string") field.help = item.help;
    if (Array.isArray(item.options)) {
      field.options = item.options.map((o) => String(o)).filter(Boolean);
    }
    if ((type === "select" || type === "multiselect") && !field.options?.length) {
      errors.push(`user_config_schema[${index}] 为选择类型时必须提供 options`);
    }
    fields.push(field);
  }
  return fields;
}

/** 校验专家定义：Markdown 必填，成员快照必须结构完整，运行时仅支持 agent 模式。 */
export function validateExpertDefinition(raw: unknown): DefinitionResult<ExpertDefinition> {
  const errors: string[] = [];
  if (!isRecord(raw)) return { ok: false, errors: ["definition 必须是对象"] };

  const markdown = typeof raw.markdown === "string" ? raw.markdown.trim() : "";
  if (!markdown) errors.push("markdown 不能为空");
  else if (markdown.length > MAX_MARKDOWN_LEN) {
    errors.push(`markdown 超过上限（${MAX_MARKDOWN_LEN} 字符）`);
  }

  const userConfigSchema = parseUserConfigSchema(raw.user_config_schema, errors);

  const members: { name: string; markdown: string }[] = [];
  if (raw.members !== undefined) {
    if (!Array.isArray(raw.members)) {
      errors.push("members 必须是数组");
    } else {
      const seen = new Set<string>();
      for (const [index, item] of raw.members.entries()) {
        if (!isRecord(item)) {
          errors.push(`members[${index}] 必须是对象`);
          continue;
        }
        const name = typeof item.name === "string" ? item.name.trim() : "";
        const memberMarkdown = typeof item.markdown === "string" ? item.markdown.trim() : "";
        if (!name || !/^[a-z0-9][a-z0-9-]{0,63}$/.test(name)) {
          errors.push(`members[${index}].name 须为小写字母/数字/连字符，长度 1..64`);
        }
        if (!memberMarkdown) errors.push(`members[${index}].markdown 不能为空`);
        if (seen.has(name)) errors.push(`重复的团队成员：${name}`);
        seen.add(name);
        if (name && memberMarkdown) members.push({ name, markdown: memberMarkdown });
      }
    }
  }

  let runtime: ExpertDefinition["runtime"];
  if (raw.runtime !== undefined) {
    if (!isRecord(raw.runtime)) {
      errors.push("runtime 必须是对象");
    } else {
      const mode = raw.runtime.mode;
      if (mode !== "agent") {
        errors.push("runtime.mode 当前仅支持 agent（工作流模式尚未启用）");
      }
      const maxTurns = raw.runtime.max_turns;
      if (
        maxTurns !== undefined &&
        (typeof maxTurns !== "number" || maxTurns < 1 || maxTurns > 100)
      ) {
        errors.push("runtime.max_turns 必须是 1..100 的数字");
      }
      const codemode = raw.runtime.codemode;
      if (codemode !== undefined) {
        if (!isRecord(codemode)) errors.push("runtime.codemode 必须是对象");
        else if (codemode.enabled === true) {
          errors.push("runtime.codemode.enabled 暂不支持开启（pi-codemode 尚未接入）");
        }
      }
      runtime = {
        mode: "agent",
        ...(codemode !== undefined ? { codemode: { enabled: false } } : {}),
        ...(typeof maxTurns === "number" ? { max_turns: maxTurns } : {}),
      };
    }
  }

  if (errors.length > 0) return { ok: false, errors };
  const value: ExpertDefinition = { spec_version: SPEC_VERSION, markdown };
  if (userConfigSchema) value.user_config_schema = userConfigSchema;
  if (members.length > 0) value.members = members;
  if (runtime) value.runtime = runtime;
  return { ok: true, value };
}

const SKILL_NAME_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;

/** 校验技能定义：名称遵循 Agent Skills 规范，正文必填。 */
export function validateSkillDefinition(raw: unknown): DefinitionResult<SkillDefinition> {
  const errors: string[] = [];
  if (!isRecord(raw)) return { ok: false, errors: ["definition 必须是对象"] };
  if (!isRecord(raw.skill)) return { ok: false, errors: ["skill 段必填"] };

  const skill = raw.skill;
  const name = typeof skill.name === "string" ? skill.name.trim() : "";
  const description = typeof skill.description === "string" ? skill.description.trim() : "";
  const content = typeof skill.content === "string" ? skill.content.trim() : "";

  if (!SKILL_NAME_RE.test(name) || name.length > 64) {
    errors.push("skill.name 须为小写字母/数字/连字符，不含连续或首尾连字符，长度 ≤ 64");
  }
  if (!description) errors.push("skill.description 不能为空");
  else if (description.length > 1024) errors.push("skill.description 不能超过 1024 个字符");
  if (!content) errors.push("skill.content（SKILL.md 正文）不能为空");

  let files: Record<string, string> | undefined;
  if (skill.files !== undefined) {
    if (!isRecord(skill.files)) {
      errors.push("skill.files 必须是 { 路径: 文本内容 } 对象");
    } else {
      files = {};
      for (const [path, value] of Object.entries(skill.files)) {
        if (path.includes("..") || path.startsWith("/") || path.includes("\\")) {
          errors.push(`skill.files 路径非法：${path}`);
          continue;
        }
        if (typeof value !== "string") {
          errors.push(`skill.files["${path}"] 必须是文本`);
          continue;
        }
        files[path] = value;
      }
    }
  }

  if (errors.length > 0) return { ok: false, errors };
  return {
    ok: true,
    value: {
      spec_version: SPEC_VERSION,
      skill: { name, description, content, ...(files ? { files } : {}) },
    },
  };
}

/** 字段声明校验：MCP 的 env_schema 与 CLI 的 env 共用同一套规则。 */
function parseConnectorValueFields(
  raw: unknown,
  where: string,
  errors: string[],
): ConnectorValueField[] | undefined {
  if (raw === undefined || raw === null) return undefined;
  if (!Array.isArray(raw)) {
    errors.push(`${where} 必须是数组`);
    return undefined;
  }
  const fields: ConnectorValueField[] = [];
  const seen = new Set<string>();
  for (const [index, item] of raw.entries()) {
    if (!isRecord(item)) {
      errors.push(`${where}[${index}] 必须是对象`);
      continue;
    }
    const key = typeof item.key === "string" ? item.key.trim() : "";
    const label = typeof item.label === "string" ? item.label.trim() : "";
    if (!/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(key)) {
      errors.push(`${where}[${index}].key 须为字母开头的字母/数字/下划线/连字符（≤64）`);
    }
    if (!label) errors.push(`${where}[${index}].label 不能为空`);
    if (seen.has(key)) errors.push(`${where} 存在重复字段：${key}`);
    seen.add(key);

    const field: ConnectorValueField = { key, label };
    if (typeof item.description === "string" && item.description.trim()) {
      field.description = item.description.trim();
    }
    if (item.required === true) field.required = true;
    if (item.secret === true) field.secret = true;
    if (typeof item.placeholder === "string") field.placeholder = item.placeholder;
    // 凭据字段不允许带默认值：默认值会随包分发，等于把凭据写进公开定义
    if (item.secret === true && typeof item.default === "string" && item.default.trim()) {
      errors.push(`${where}[${index}] 标记为凭据，不能提供默认值`);
    }
    if (typeof item.default === "string" && item.default !== "") field.default = item.default;
    if (Array.isArray(item.options)) {
      field.options = item.options.map((o) => String(o)).filter(Boolean);
    }
    fields.push(field);
  }
  return fields;
}

/** 校验连接器定义：内置预设与自定义地址二选一，凭据不落定义。 */
export function validateConnectorDefinition(raw: unknown): DefinitionResult<ConnectorDefinition> {
  const errors: string[] = [];
  if (!isRecord(raw)) return { ok: false, errors: ["definition 必须是对象"] };
  if (!isRecord(raw.connector)) return { ok: false, errors: ["connector 段必填"] };

  const connector = raw.connector;
  const kind = connector.kind === "cli" ? "cli" : "mcp";

  if (kind === "cli") {
    return validateCliConnectorDefinition(connector, errors);
  }
  return validateMcpConnectorDefinition(connector, errors);
}

/** CLI 连接器：必须有合法 cli spec，transport 无意义（固定 stdio 语义）。 */
function validateCliConnectorDefinition(
  connector: Record<string, unknown>,
  errors: string[],
): DefinitionResult<ConnectorDefinition> {
  const cli = validateCliSpec(connector.cli);
  if (!cli.ok) errors.push(...cli.errors.map((e) => `cli.${e}`));

  if (errors.length > 0) return { ok: false, errors };
  return {
    ok: true,
    value: {
      spec_version: SPEC_VERSION,
      connector: {
        kind: "cli",
        transport: "stdio",
        auth: { type: "none" },
        cli: cli.ok ? cli.value : undefined,
      },
    },
  };
}

function validateMcpConnectorDefinition(
  connector: Record<string, unknown>,
  errors: string[],
): DefinitionResult<ConnectorDefinition> {
  const presetKey = typeof connector.preset_key === "string" ? connector.preset_key.trim() : "";
  const transport = connector.transport;

  if (transport !== "stdio" && transport !== "http") {
    errors.push("connector.transport 必须是 stdio 或 http");
  }
  if (!presetKey) {
    if (transport === "http") {
      const url = typeof connector.url === "string" ? connector.url.trim() : "";
      if (!url) errors.push("自定义 HTTP 连接器必须提供 connector.url");
      else {
        try {
          const parsed = new URL(url);
          if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
            errors.push("connector.url 必须是 http(s) 地址");
          }
        } catch {
          errors.push("connector.url 不是合法 URL");
        }
      }
    } else if (transport === "stdio") {
      errors.push("stdio 连接器必须使用内置预设（preset_key），不允许市场下发启动命令");
    }
  }

  const envSchema = parseConnectorValueFields(connector.env_schema, "connector.env_schema", errors);

  let auth: ConnectorDefinition["connector"]["auth"];
  if (connector.auth !== undefined) {
    if (!isRecord(connector.auth)) {
      errors.push("connector.auth 必须是对象");
    } else {
      const type = connector.auth.type;
      if (type !== "none" && type !== "bearer" && type !== "header") {
        errors.push("connector.auth.type 必须是 none / bearer / header");
      } else if (type === "none") {
        auth = { type };
      } else {
        const header =
          typeof connector.auth.header === "string" ? connector.auth.header.trim() : "";
        if (type === "header" && !header) errors.push("auth.type=header 时必须提供 auth.header");
        auth = header ? { type, header } : { type };
      }
    }
  }

  if (errors.length > 0) return { ok: false, errors };
  return {
    ok: true,
    value: {
      spec_version: SPEC_VERSION,
      connector: {
        ...(presetKey ? { preset_key: presetKey } : {}),
        transport: transport as "stdio" | "http",
        ...(typeof connector.url === "string" ? { url: connector.url.trim() } : {}),
        ...(auth ? { auth } : {}),
        ...(envSchema && envSchema.length > 0 ? { env_schema: envSchema } : {}),
      },
    },
  };
}

/** 按品类分派校验。 */
export function validateDefinition(
  kind: MarketKind,
  raw: unknown,
): DefinitionResult<MarketDefinition> {
  switch (kind) {
    case "expert":
      return validateExpertDefinition(raw);
    case "skill":
      return validateSkillDefinition(raw);
    case "connector":
      return validateConnectorDefinition(raw);
  }
}

/** 从专家定义里取出 Markdown，供安装时解析。 */
export function expertMarkdownOf(definition: MarketDefinition): string | null {
  return typeof (definition as ExpertDefinition).markdown === "string"
    ? (definition as ExpertDefinition).markdown
    : null;
}

/** 从技能定义里取出技能名（作为物化后 skills.name）。 */
export function skillNameOf(definition: MarketDefinition): string | null {
  const skill = (definition as SkillDefinition).skill;
  return skill && typeof skill.name === "string" ? skill.name : null;
}

/**
 * 商品形态：专家团（team）还是单专家（agent）。
 *
 * 唯一依据是专家 Markdown 的 frontmatter `expert_type`——与运行时装配用的是同一份事实，
 * 不做第二套判断（比如「members 非空就是团队」会把带成员快照的单专家误判成团队）。
 *
 * 技能与连接器没有形态，返回空串。
 */
export type MarketVariant = "" | "team";

export function marketVariantOf(kind: MarketKind, definition: unknown): MarketVariant {
  if (kind !== "expert") return "";
  const markdown = (definition as { markdown?: unknown } | null | undefined)?.markdown;
  if (typeof markdown !== "string") return "";
  // frontmatter 只在文件头，用 ^--- 锚定，避免正文里出现 expert_type: team 被误读
  const match = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---/.exec(markdown);
  if (!match) return "";
  const block = match[1] ?? "";
  return /^expert_type:\s*["']?team["']?\s*$/m.test(block) ? "team" : "";
}
