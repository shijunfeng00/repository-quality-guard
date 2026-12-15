import { NextRequest } from "next/server";
import { and, eq } from "drizzle-orm";
import { db } from "@/db";
import { experts } from "@/db/schema";
import { errorResponse, requirePermission, requireWs } from "@/lib/auth";
import { addResourcePolicy, removeResourcePolicies } from "@/lib/authorization";
import { SCOPES } from "@/lib/scopes";
import { parseFrontmatter } from "pi-server";
import { prepareExpertWrite, type ExpertPayload } from "../route";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** GET /api/experts/[id] — 专家详情（含 Markdown 原文，供 Markdown 编辑 tab）。 */
export async function GET(request: NextRequest, context: { params: Promise<{ id: string }> }) {
  const auth = await requireWs(request);
  if (!auth.ok) return auth.response;
  const { id } = await context.params;
  const perm = await requirePermission(auth.ctx, `experts:${id}`, "read", SCOPES["experts:read"]);
  if (!perm.ok) return perm.response;

  const rows = await db
    .select()
    .from(experts)
    .where(and(eq(experts.id, id), eq(experts.workspaceId, auth.ctx.wsId)))
    .limit(1);
  const row = rows[0];
  if (!row) return errorResponse("专家不存在", 404);
  const { data, body } = parseFrontmatter(row.contentMd);
  return Response.json({
    expert: {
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
      system_key: row.systemKey,
      created_at: row.createdAt,
      updated_at: row.updatedAt,
    },
  });
}

function toStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((v) => String(v).trim()).filter(Boolean);
  if (typeof value === "string" && value.trim()) return [value.trim()];
  return [];
}

/** PUT /api/experts/[id] — 更新专家（含分享/取消分享）。 */
export async function PUT(request: NextRequest, context: { params: Promise<{ id: string }> }) {
  const auth = await requireWs(request);
  if (!auth.ok) return auth.response;
  const { id } = await context.params;
  const perm = await requirePermission(auth.ctx, `experts:${id}`, "write", SCOPES["experts:write"]);
  if (!perm.ok) return perm.response;

  let payload: ExpertPayload;
  try {
    payload = (await request.json()) as ExpertPayload;
  } catch {
    return errorResponse("请求体不是合法 JSON");
  }

  const current = await db
    .select({
      groupId: experts.groupId,
      contentMd: experts.contentMd,
      systemKey: experts.systemKey,
    })
    .from(experts)
    .where(and(eq(experts.id, id), eq(experts.workspaceId, auth.ctx.wsId)))
    .limit(1);
  const row = current[0];
  if (!row) return errorResponse("专家不存在", 404);
  if (row.systemKey) return errorResponse("平台内置专家不可修改", 403);

  // 只改启用状态 / 分组时不必重写 Markdown（避免无谓的派生列重算）
  const touchesDefinition =
    payload.content_md !== undefined ||
    payload.name !== undefined ||
    payload.display_name !== undefined ||
    payload.description !== undefined ||
    payload.category !== undefined ||
    payload.profession !== undefined ||
    payload.expert_type !== undefined ||
    payload.tags !== undefined ||
    payload.quick_prompts !== undefined ||
    payload.icon !== undefined ||
    payload.tools !== undefined ||
    payload.skills !== undefined ||
    payload.connectors !== undefined ||
    payload.members !== undefined ||
    payload.body !== undefined;

  if (touchesDefinition) {
    // 未提供 content_md 且本次只改了非定义字段时，沿用库中原文继续校验。
    const prepared = await prepareExpertWrite(auth.ctx.wsId, payload);
    if (!prepared.ok) return errorResponse(prepared.error);

    await db
      .update(experts)
      .set({
        name: prepared.parsed.name,
        displayName: prepared.parsed.displayName,
        description: prepared.parsed.description,
        category: prepared.parsed.category,
        profession: prepared.parsed.profession,
        expertType: prepared.parsed.expertType,
        tags: prepared.parsed.tags,
        quickPrompts: prepared.parsed.quickPrompts,
        contentMd: prepared.contentMd,
        skillIds: prepared.skillIds,
        mcpServerIds: prepared.mcpServerIds,
        subagentIds: prepared.subagentIds,
        tools: prepared.parsed.tools,
        icon: prepared.parsed.icon,
      })
      .where(eq(experts.id, id));
  }

  if (payload.is_enabled !== undefined) {
    await db.update(experts).set({ isEnabled: payload.is_enabled }).where(eq(experts.id, id));
  }

  if (
    payload.group_id !== undefined &&
    String(payload.group_id ?? "") !== String(row.groupId ?? "")
  ) {
    if (row.groupId) {
      await removeResourcePolicies(row.groupId, auth.ctx.wsId, "experts", id);
    }
    if (payload.group_id) {
      await addResourcePolicy(payload.group_id, auth.ctx.wsId, "experts", id, ["read"]);
    }
    await db
      .update(experts)
      .set({ groupId: payload.group_id ?? null })
      .where(eq(experts.id, id));
  }
  return Response.json({ ok: true });
}

/** DELETE /api/experts/[id] — 删除专家（方案B：代码显式解绑会话，无外键级联）。 */
export async function DELETE(request: NextRequest, context: { params: Promise<{ id: string }> }) {
  const auth = await requireWs(request);
  if (!auth.ok) return auth.response;
  const { id } = await context.params;
  const perm = await requirePermission(
    auth.ctx,
    `experts:${id}`,
    "delete",
    SCOPES["experts:write"],
  );
  if (!perm.ok) return perm.response;

  const rows = await db
    .select({ groupId: experts.groupId, systemKey: experts.systemKey })
    .from(experts)
    .where(and(eq(experts.id, id), eq(experts.workspaceId, auth.ctx.wsId)))
    .limit(1);
  const row = rows[0];
  if (!row) return errorResponse("专家不存在", 404);
  if (row.systemKey) return errorResponse("平台内置专家不可删除", 403);

  // 专家不与会话绑定（只记录在历史 Run 上），因此删除无需解绑；
  // 已完成的 Run 保留 expert_id 作为审计痕迹，运行时按 id 查不到即视为通用回答。
  await db.delete(experts).where(eq(experts.id, id));
  await removeResourcePolicies(auth.ctx.userId, auth.ctx.wsId, "experts", id);
  if (row.groupId) await removeResourcePolicies(row.groupId, auth.ctx.wsId, "experts", id);
  return Response.json({ ok: true });
}
