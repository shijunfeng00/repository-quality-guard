import { parseFrontmatter, serializeFrontmatter, type FrontmatterData } from "./frontmatter.ts";

/**
 * 专家 Markdown（experts.content_md）解析/序列化。
 *
 * 与 subagents.ts 同构：frontmatter 承载可筛选/可索引的结构化字段，正文是注入系统提示词的角色指令。
 * Markdown 是唯一事实源，数据库的 name/display_name/description/category/tools/icon 等列都是
 * 派生索引缓存，每次写入时由本模块重建。
 */

/** 专家 slug 规范：小写字母/数字/连字符，允许单个连字符分隔，长度 ≤ 100。 */
export const EXPERT_NAME_RE = /^[a-z0-9][a-z0-9-]{0,99}$/;

/** 内置专家/工具/技能保留前缀，用户创建时拒绝，避免与平台供给撞名。 */
export const RESERVED_PREFIX = "neo-";

export const EXPERT_MAX_BODY_LEN = 60_000;
export const EXPERT_MAX_DESCRIPTION_LEN = 500;
export const EXPERT_MAX_DISPLAY_NAME_LEN = 100;

/** 正文必须出现的段落（二级标题），保证专家具备可用的行为约束。 */
const REQUIRED_SECTIONS = ["职责", "工作方法", "边界", "输出格式"] as const;

/** 密钥特征：命中即拒绝落库，避免把凭据写进提示词。 */
const SECRET_PATTERNS: readonly RegExp[] = [
  /\bsk-[A-Za-z0-9_-]{12,}/,
  /\bBearer\s+[A-Za-z0-9._-]{16,}/i,
  /\bAKIA[0-9A-Z]{16}\b/,
  /\bghp_[A-Za-z0-9]{20,}\b/,
];

/** 未填占位符：{{...}} 或 <...> 形式的模板残留。 */
const PLACEHOLDER_RE = /\{\{[^}]{1,60}\}\}/;

export interface ParsedExpert {
  /** slug，小写字母/数字/连字符 */
  name: string;
  /** 展示名（允许中文） */
  displayName: string;
  description: string;
  category: string;
  /** 职业头衔（卡片标题）；空则回退 displayName */
  profession: string;
  /** 完整 URL 或技能包内相对路径；null = 未配置 */
  icon: string | null;
  /** agent = 单专家；team = 专家团 */
  expertType: ExpertType;
  /** 擅长领域标签（0 或恰好 3 个） */
  tags: string[];
  /** 推荐提问（0 或恰好 3 个），对话空态展示 */
  quickPrompts: string[];
  /** 非系统工具白名单（按工具名）；空数组 = 不限 */
  tools: string[];
  /** 技能 slug 或 name 白名单；空数组 = 继承工作空间全部可见技能 */
  skills: string[];
  /** 连接器 name 白名单；空数组 = 继承工作空间全部可见连接器 */
  connectors: string[];
  /** 团队成员 subagent 名称白名单（仅 team）；空数组 = 继承全部可见成员 */
  members: string[];
  /** 正文 = 专家角色指令，注入系统提示词 */
  body: string;
  /** 非阻断提示（描述过短、缺少关键词等），不阻止保存 */
  warnings: string[];
}

/** 专家类型：单专家 / 专家团。 */
export type ExpertType = "agent" | "team";

export const EXPERT_TYPES: readonly ExpertType[] = ["agent", "team"];

/** 标签与推荐提问的数量约束：要么不配，要么恰好 3 条（对齐专家包的展示规范）。 */
export const EXPERT_LIST_ITEM_COUNT = 3;

export const EXPERT_MAX_TAG_LEN = 30;
export const EXPERT_MAX_PROMPT_LEN = 200;

export interface ExpertParseOptions {
  /** 当前工作空间可见的技能名（用于校验引用是否存在）。缺省跳过校验。 */
  knownSkills?: string[];
  /** 当前工作空间可见的连接器名。缺省跳过校验。 */
  knownConnectors?: string[];
  /** 当前工作空间可选的非系统工具名。缺省跳过校验。 */
  knownTools?: string[];
  /** 当前工作空间可见的团队成员名。缺省跳过校验。 */
  knownMembers?: string[];
}

export type ExpertParseResult = { ok: true; value: ParsedExpert } | { ok: false; errors: string[] };

function toStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((v) => String(v).trim()).filter(Boolean);
  if (typeof value === "string" && value.trim()) return [value.trim()];
  return [];
}

function normalizeIcon(raw: string): string | null {
  const value = raw.trim();
  if (!value) return null;
  // 技能包内相对路径：不以协议开头，且不含 .. 穿越
  if (!/^[a-z][a-z0-9+.-]*:/i.test(value)) {
    if (value.startsWith("/") || value.includes("..") || value.includes("\\")) return null;
    return value;
  }
  try {
    const parsed = new URL(value);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return null;
    return value;
  } catch {
    return null;
  }
}

/**
 * 解析专家 Markdown。非法时返回 errors（不抛异常，供工具、API 校验与保存前检查复用）。
 * warnings 是非阻断的质量提示，会一并交给模型以便自我改进。
 */
export function parseExpertMd(
  contentMd: string,
  options: ExpertParseOptions = {},
): ExpertParseResult {
  const errors: string[] = [];
  const warnings: string[] = [];

  const { data, body } = parseFrontmatter(contentMd);

  const name = typeof data.name === "string" ? data.name.trim() : "";
  if (!EXPERT_NAME_RE.test(name)) {
    errors.push("frontmatter name 须为小写字母/数字/连字符，长度 1..100，且以字母或数字开头");
  } else if (name.startsWith(RESERVED_PREFIX)) {
    errors.push(`name 不能以内置保留前缀「${RESERVED_PREFIX}」开头`);
  }

  const displayName =
    typeof data.display_name === "string" && data.display_name.trim()
      ? data.display_name.trim()
      : name;
  if (displayName.length > EXPERT_MAX_DISPLAY_NAME_LEN) {
    errors.push(`display_name 不能超过 ${EXPERT_MAX_DISPLAY_NAME_LEN} 个字符`);
  }

  const description = typeof data.description === "string" ? data.description.trim() : "";
  if (!description) {
    errors.push("frontmatter description 不能为空");
  } else if (description.length > EXPERT_MAX_DESCRIPTION_LEN) {
    errors.push(`description 不能超过 ${EXPERT_MAX_DESCRIPTION_LEN} 个字符`);
  } else if (/[\r\n]/.test(description)) {
    errors.push("description 必须是单行文本");
  } else if (description.length < 20) {
    warnings.push(
      "description 偏短，建议说明「做什么 + 什么时候用」，便于主智能体判断何时切换专家",
    );
  }

  const category = typeof data.category === "string" ? data.category.trim() : "";

  const profession = typeof data.profession === "string" ? data.profession.trim() : "";
  if (profession.length > EXPERT_MAX_DISPLAY_NAME_LEN) {
    errors.push(`profession 不能超过 ${EXPERT_MAX_DISPLAY_NAME_LEN} 个字符`);
  }

  const rawExpertType = typeof data.expert_type === "string" ? data.expert_type.trim() : "";
  let expertType: ExpertType = "agent";
  if (rawExpertType) {
    if (!(EXPERT_TYPES as readonly string[]).includes(rawExpertType)) {
      errors.push(`expert_type 只能是 agent 或 team，收到：${rawExpertType}`);
    } else {
      expertType = rawExpertType as ExpertType;
    }
  }

  const tags = toStringList(data.tags);
  if (tags.length > 0 && tags.length !== EXPERT_LIST_ITEM_COUNT) {
    errors.push(`tags 要么留空，要么恰好 ${EXPERT_LIST_ITEM_COUNT} 个（当前 ${tags.length} 个）`);
  }
  for (const tag of tags) {
    if (tag.length > EXPERT_MAX_TAG_LEN) {
      errors.push(`标签「${tag}」超过 ${EXPERT_MAX_TAG_LEN} 个字符`);
    }
    if (/[\r\n]/.test(tag)) errors.push("标签不能包含换行");
  }

  const quickPrompts = toStringList(data.quick_prompts);
  if (quickPrompts.length > 0 && quickPrompts.length !== EXPERT_LIST_ITEM_COUNT) {
    errors.push(
      `quick_prompts 要么留空，要么恰好 ${EXPERT_LIST_ITEM_COUNT} 条（当前 ${quickPrompts.length} 条）`,
    );
  }
  for (const prompt of quickPrompts) {
    if (prompt.length > EXPERT_MAX_PROMPT_LEN) {
      errors.push(`推荐提问超过 ${EXPERT_MAX_PROMPT_LEN} 个字符：${prompt.slice(0, 20)}…`);
    }
  }

  const rawIcon = typeof data.icon === "string" ? data.icon : "";
  const icon = normalizeIcon(rawIcon);
  if (rawIcon.trim() && !icon) {
    errors.push("icon 仅支持 http(s) 完整 URL 或技能包内相对路径（如 assets/icon.svg）");
  }

  const tools = toStringList(data.tools);
  const skills = toStringList(data.skills);
  const connectors = toStringList(data.connectors);
  const members = toStringList(data.members);

  // 团队与成员的语义互斥：team 必须有成员，agent 不能有成员。
  // 允许团队成员为空是有意的降级（成员被逐个删除后仍可保存），但会给出 warning，
  // 因为那样的专家团在运行时退化为普通专家。
  if (expertType === "team" && members.length === 0) {
    warnings.push("专家团尚未绑定子智能体，运行时会按普通专家处理；请选择至少一个子智能体");
  }
  if (expertType === "agent" && members.length > 0) {
    errors.push("expert_type=agent 时不能声明 members；如需团队协作请把 expert_type 设为 team");
  }

  if (options.knownTools) {
    for (const tool of tools) {
      if (!options.knownTools.includes(tool)) errors.push(`未知工具：${tool}`);
    }
  }
  if (options.knownSkills) {
    const known = new Set(options.knownSkills);
    for (const skill of skills) {
      if (!known.has(skill)) errors.push(`未知技能：${skill}（请先在能力页添加该技能）`);
    }
  }
  if (options.knownConnectors) {
    const known = new Set(options.knownConnectors);
    for (const connector of connectors) {
      if (!known.has(connector)) errors.push(`未知连接器：${connector}（请先在能力页连接该服务）`);
    }
  }
  if (options.knownMembers) {
    const known = new Set(options.knownMembers);
    for (const member of members) {
      if (!known.has(member)) {
        errors.push(`未知子智能体：${member}（请先在「子智能体」页创建）`);
      }
    }
  }

  const trimmedBody = body.trim();
  if (!trimmedBody) {
    errors.push("正文（专家角色指令）不能为空");
  } else if (trimmedBody.length > EXPERT_MAX_BODY_LEN) {
    errors.push(`正文不能超过 ${EXPERT_MAX_BODY_LEN} 个字符`);
  } else {
    const missing = REQUIRED_SECTIONS.filter(
      (section) => !new RegExp(`^##\\s*${section}`, "m").test(trimmedBody),
    );
    if (missing.length > 0) {
      warnings.push(
        `正文缺少小节：${missing.map((s) => `## ${s}`).join("、")}（建议补齐，便于模型稳定执行）`,
      );
    }
  }

  if (PLACEHOLDER_RE.test(contentMd)) {
    errors.push("内容中残留 {{...}} 占位符，请替换为具体内容后再保存");
  }

  if (SECRET_PATTERNS.some((re) => re.test(trimmedBody))) {
    errors.push("正文疑似包含密钥/令牌，请移除凭据后再保存（凭据应配置在模型或连接器中）");
  }

  if (errors.length > 0) return { ok: false, errors };
  return {
    ok: true,
    value: {
      name,
      displayName,
      description,
      category,
      profession,
      icon,
      expertType,
      tags,
      quickPrompts,
      tools,
      skills,
      connectors,
      members,
      body: trimmedBody,
      warnings,
    },
  };
}

export interface ExpertFields {
  name: string;
  displayName: string;
  description: string;
  category: string;
  profession?: string;
  icon: string | null;
  expertType?: ExpertType;
  tags?: string[];
  quickPrompts?: string[];
  tools: string[];
  skills: string[];
  connectors: string[];
  /** 团队成员（仅 team） */
  members?: string[];
}

/** 表单字段 → 专家 Markdown 原文（frontmatter + 正文）。 */
export function serializeExpertMd(fields: ExpertFields, body: string): string {
  const data: FrontmatterData = {
    name: fields.name,
    display_name: fields.displayName,
    category: fields.category,
    description: fields.description,
  };
  if (fields.profession?.trim()) data.profession = fields.profession.trim();
  if (fields.expertType === "team") data.expert_type = "team";
  if (fields.icon) data.icon = fields.icon;
  if (fields.tags && fields.tags.length > 0) data.tags = fields.tags;
  if (fields.quickPrompts && fields.quickPrompts.length > 0) {
    data.quick_prompts = fields.quickPrompts;
  }
  if (fields.tools.length > 0) data.tools = fields.tools;
  if (fields.skills.length > 0) data.skills = fields.skills;
  if (fields.connectors.length > 0) data.connectors = fields.connectors;
  if (fields.members && fields.members.length > 0) data.members = fields.members;
  return `${serializeFrontmatter(data)}\n${body.trim()}\n`;
}

/** 从 Markdown 原文剥离 frontmatter，取正文（供表单模式编辑）。 */
export function extractExpertBody(contentMd: string): string {
  const match = /^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*\r?\n?/.exec(contentMd);
  return match ? contentMd.slice(match[0].length).trim() : contentMd.trim();
}

/**
 * 专家系统提示词段：角色指令 + 已填的用户配置。
 * 能力白名单（技能/连接器/工具）由运行时裁剪数组实现，不写进提示词——提示词不是授权。
 */
export function expertPromptSection(
  displayName: string,
  body: string,
  userConfig?: { label: string; value: string }[],
): string {
  const parts = [`## 当前专家：${displayName}`, body];
  const filled = (userConfig ?? []).filter((item) => item.value.trim());
  if (filled.length > 0) {
    parts.push(`### 企业信息\n${filled.map((i) => `- ${i.label}：${i.value}`).join("\n")}`);
  }
  return parts.join("\n\n");
}

/**
 * 专家团的调度约定（追加在团队专家的正文之后）。
 *
 * 与 subagents.ts 的 subagentPromptSection 刻意分工，避免两段话术重复：
 * - subagentPromptSection：负责「有哪些子智能体、什么条件下必须委派」；
 * - 这里只补专家团特有的那一条：专业结论必须由子智能体产出，不得代写。
 */
export function teamPromptSection(teamName: string, memberNames: string[]): string {
  if (memberNames.length === 0) return "";
  return [
    `## 专家团：${teamName}`,
    `可用子智能体：${memberNames.join("、")}。`,
    "若请求属于某个子智能体的职责范围，必须先委派给对应子智能体，再基于它的结论作答。",
    "你可以编排、串联与排版，但不得代替子智能体编写其专业结论。",
  ].join("\n");
}
