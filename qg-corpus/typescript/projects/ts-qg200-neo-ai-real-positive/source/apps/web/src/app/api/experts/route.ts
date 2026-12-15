import { NextRequest } from "next/server";
import { desc, eq } from "drizzle-orm";
import { db } from "@/db";
import { experts } from "@/db/schema";
import { errorResponse, requirePermission, requireWs } from "@/lib/auth";
import { addResourcePolicy } from "@/lib/authorization";
import {
  expertDeclared,
  expertOriginInfo,
  loadCapabilityNameCatalog,
} from "@/lib/capabilities/contract";
import { saveExpert } from "@/lib/expert-save";
import { loadExpertReferenceCatalog } from "@/lib/expert-catalog";
import { parseFrontmatter, parseExpertMd } from "pi-server";
import { SCOPES } from "@/lib/scopes";
import { visibleCondition } from "@/lib/visibility";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const visible = (wsId: string, userId: string) =>
  visibleCondition(experts.workspaceId, experts.createdBy, experts.groupId, wsId, userId);

/** GET /api/experts — 当前工作空间可见的专家列表。 */
export async function GET(request: NextRequest) {
  const auth = await requireWs(request);
  if (!auth.ok) return auth.response;
  const perm = await requirePermission(
    auth.ctx,
    `workspaces:${auth.ctx.wsId}`,
    "read",
    SCOPES["experts:read"],
  );
  if (!perm.ok) return perm.response;

  const rows = await db
    .select()
    .from(experts)
    .where(visible(auth.ctx.wsId, auth.ctx.userId))
    .orderBy(desc(experts.createdAt));

  const catalog = await loadCapabilityNameCatalog(auth.ctx.wsId);

  // 前端按行内字段渲染卡片；Markdown 原文一并返回，供 Markdown 编辑 tab 直接使用。
  // body / skills / connectors 是表单回填需要的定义字段：编辑表单整份重写 Markdown，
  // 客户端手里没有这些值就只能提交空数组，保存时会把白名单和正文一起抹掉。
  return Response.json({
    experts: rows.map((row) => {
      const { data, body } = parseFrontmatter(row.contentMd);
      const declared = expertDeclared(row);
      // 名称目录把 id 还原成可读名：声明了但资源已删除/停用的绑定也要能显示，
      // 否则卡片会静默少一项，用户看不出专家的能力被削掉了。
      const names = (ids: string[], catalogMap: Map<string, string>) =>
        ids.map((id) => catalogMap.get(id) ?? "(已删除)");
      return {
        id: row.id,
        workspace_id: row.workspaceId,
        created_by: row.createdBy,
        group_id: row.groupId,
        name: row.name,
        display_name: row.displayName,
        description: row.description,
        category: row.category,
        content_md: row.contentMd,
        body: body.trim(),
        skills: toStringList(data.skills),
        connectors: toStringList(data.connectors),
        members: toStringList(data.members),
        icon: row.icon,
        tools: (row.tools ?? []) as string[],
        expert_type: row.expertType,
        profession: row.profession,
        tags: (row.tags ?? []) as string[],
        quick_prompts: (row.quickPrompts ?? []) as string[],
        is_enabled: row.isEnabled,
        // 内置专家在 UI 上不可编辑/删除。这个字段以前不返回，
        // 前端的 system_key 判断因此永远不会命中。
        system_key: row.systemKey,
        // 已绑定的可读名（与运行时的 id 解析结果对齐）
        declared: {
          skills: names(declared.skills, catalog.skills),
          connectors: names(declared.connectors, catalog.connectors),
          subagents: names(declared.subagents, catalog.subagents),
          tools: declared.tools,
        },
        origin: expertOriginInfo({ systemKey: row.systemKey }),
        created_at: row.createdAt,
        updated_at: row.updatedAt,
      };
    }),
  });
}

function toStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((v) => String(v).trim()).filter(Boolean);
  if (typeof value === "string" && value.trim()) return [value.trim()];
  return [];
}

export interface ExpertPayload {
  /** 完整专家 Markdown（frontmatter + 正文）。与下方表单字段二选一。 */
  content_md?: string;
  /** 表单模式字段；提供时由服务端序列化成 Markdown。 */
  name?: string;
  display_name?: string;
  description?: string;
  category?: string;
  profession?: string;
  expert_type?: "agent" | "team";
  tags?: string[];
  quick_prompts?: string[];
  icon?: string | null;
  tools?: string[];
  skills?: string[];
  connectors?: string[];
  members?: string[];
  body?: string;
  group_id?: string | null;
  is_enabled?: boolean;
}

/**
 * POST /api/experts — 新建专家。
 *
 * Markdown 是唯一事实源：可以直传 content_md，也可以传表单字段由服务端序列化。
 * 落库前统一走 parseExpertMd 校验，并解析 skills/connectors 的名称到真实 id。
 */
export async function POST(request: NextRequest) {
  const auth = await requireWs(request);
  if (!auth.ok) return auth.response;
  const perm = await requirePermission(auth.ctx, "experts:*", "write", SCOPES["experts:write"]);
  if (!perm.ok) return perm.response;

  let payload: ExpertPayload;
  try {
    payload = (await request.json()) as ExpertPayload;
  } catch {
    return errorResponse("请求体不是合法 JSON");
  }

  const prepared = await prepareExpertWrite(auth.ctx.wsId, payload);
  if (!prepared.ok) return errorResponse(prepared.error);

  try {
    const saved = await saveExpert({
      workspaceId: auth.ctx.wsId,
      userId: auth.ctx.userId,
      parsed: prepared.parsed,
      contentMd: prepared.contentMd,
      overwrite: false,
      skillIds: prepared.skillIds,
      mcpServerIds: prepared.mcpServerIds,
      subagentIds: prepared.subagentIds,
    });

    if (payload.group_id) {
      await addResourcePolicy(payload.group_id, auth.ctx.wsId, "experts", saved.expertId, ["read"]);
      await db
        .update(experts)
        .set({ groupId: payload.group_id })
        .where(eq(experts.id, saved.expertId));
    }
    if (payload.is_enabled === false) {
      await db.update(experts).set({ isEnabled: false }).where(eq(experts.id, saved.expertId));
    }

    return Response.json(
      { expert: { id: saved.expertId }, warnings: prepared.parsed.warnings },
      { status: 201 },
    );
  } catch (err) {
    return errorResponse(err instanceof Error ? err.message : "创建失败", 409);
  }
}

export type PreparedExpert =
  | {
      ok: true;
      parsed: import("pi-server").ParsedExpert;
      contentMd: string;
      skillIds: string[];
      mcpServerIds: string[];
      subagentIds: string[];
    }
  | { ok: false; error: string };

/**
 * 请求体 → 已校验的专家定义。
 * 直接传 content_md 时原样校验；传表单字段时先序列化再走同一套校验，避免两套规则漂移。
 */
export async function prepareExpertWrite(
  wsId: string,
  payload: ExpertPayload,
): Promise<PreparedExpert> {
  const { serializeExpertMd } = await import("pi-server");

  let contentMd = payload.content_md?.trim() ?? "";
  if (!contentMd) {
    const name = payload.name?.trim() ?? "";
    if (!name) return { ok: false, error: "专家名称或 content_md 不能为空" };
    if (!payload.body?.trim()) return { ok: false, error: "专家角色指令（正文）不能为空" };
    contentMd = serializeExpertMd(
      {
        name,
        displayName: payload.display_name?.trim() || name,
        description: payload.description?.trim() ?? "",
        category: payload.category?.trim() ?? "",
        profession: payload.profession?.trim() ?? "",
        expertType: payload.expert_type === "team" ? "team" : "agent",
        tags: payload.tags ?? [],
        quickPrompts: payload.quick_prompts ?? [],
        icon: payload.icon?.trim() || null,
        tools: payload.tools ?? [],
        skills: payload.skills ?? [],
        connectors: payload.connectors ?? [],
        members: payload.members ?? [],
      },
      payload.body,
    );
  }

  const catalog = await loadExpertReferenceCatalog(wsId);

  const parsed = parseExpertMd(contentMd, {
    knownSkills: catalog.skillNames,
    knownConnectors: catalog.connectorNames,
    knownTools: catalog.toolNames,
    knownMembers: catalog.memberNames,
  });
  if (!parsed.ok) return { ok: false, error: parsed.errors.join("；") };

  return {
    ok: true,
    parsed: parsed.value,
    contentMd,
    skillIds: parsed.value.skills
      .map((n) => catalog.skillIdByName.get(n))
      .filter((id): id is string => !!id),
    mcpServerIds: parsed.value.connectors
      .map((n) => catalog.connectorIdByName.get(n))
      .filter((id): id is string => !!id),
    subagentIds: parsed.value.members
      .map((n) => catalog.memberIdByName.get(n))
      .filter((id): id is string => !!id),
  };
}
