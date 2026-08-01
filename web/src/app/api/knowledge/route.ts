import { NextRequest, NextResponse } from "next/server";
import { and, count, desc, eq, ilike, isNull } from "drizzle-orm";

import { db } from "@/db";
import { knowledge } from "@/db/schema";

export async function GET(req: NextRequest) {
  try {
    const { searchParams } = new URL(req.url);

    const page = Number(searchParams.get("page") ?? "1");
    const pageSize = Number(searchParams.get("pageSize") ?? "10");
    const keyword = searchParams.get("keyword");
    const agentType = searchParams.get("agentType");
    const isActive = searchParams.get("isActive");

    const conditions = [isNull(knowledge.deletedAt)];

    if (keyword) {
      conditions.push(ilike(knowledge.description, `%${keyword}%`));
    }

    if (agentType) {
      conditions.push(eq(knowledge.agentType, agentType));
    }

    if (isActive !== null) {
      conditions.push(eq(knowledge.isActive, isActive === "true"));
    }

    const where = and(...conditions);

    const totalResult = await db
      .select({ total: count() })
      .from(knowledge)
      .where(where);

    const total = totalResult[0]?.total ?? 0;

    const items = await db
      .select()
      .from(knowledge)
      .where(where)
      .orderBy(desc(knowledge.createdAt))
      .limit(pageSize)
      .offset((page - 1) * pageSize);

    return NextResponse.json({
      data: items,
      pagination: {
        page,
        pageSize,
        total,
        totalPages: Math.ceil(total / pageSize),
      },
    });
  } catch (error) {
    console.error(error);

    return NextResponse.json(
      {
        message: "Internal Server Error",
      },
      { status: 500 }
    );
  }
}

export async function POST(req: NextRequest) {
  try {
    const body = await req.json();

    const [item] = await db
      .insert(knowledge)
      .values({
        agentType: body.agentType,
        category: body.category ?? [],
        action: body.action,
        description: body.description,
        isActive: body.isActive ?? true,
      })
      .returning();

    return NextResponse.json(item, {
      status: 201,
    });
  } catch (error) {
    console.error(error);

    return NextResponse.json(
      {
        message: "Internal Server Error",
      },
      { status: 500 }
    );
  }
}