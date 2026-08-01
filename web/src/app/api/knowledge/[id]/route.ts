import { NextRequest, NextResponse } from "next/server";
import { and, eq, isNull } from "drizzle-orm";

import { db } from "@/db";
import { knowledge } from "@/db/schema";

type Params = {
  params: {
    id: string;
  };
};

export async function GET(_: NextRequest, { params }: Params) {
  try {
    const item = await db.query.knowledge.findFirst({
      where: and(
        eq(knowledge.id, params.id),
        isNull(knowledge.deletedAt)
      ),
    });

    if (!item) {
      return NextResponse.json(
        {
          message: "Knowledge not found",
        },
        { status: 404 }
      );
    }

    return NextResponse.json(item);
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

export async function PUT(req: NextRequest, { params }: Params) {
  try {
    const body = await req.json();

    const [item] = await db
      .update(knowledge)
      .set({
        agentType: body.agentType,
        category: body.category,
        action: body.action,
        description: body.description,
        isActive: body.isActive,
        updatedAt: new Date(),
      })
      .where(eq(knowledge.id, params.id))
      .returning();

    if (!item) {
      return NextResponse.json(
        {
          message: "Knowledge not found",
        },
        { status: 404 }
      );
    }

    return NextResponse.json(item);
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

export async function DELETE(_: NextRequest, { params }: Params) {
  try {
    const [item] = await db
      .update(knowledge)
      .set({
        deletedAt: new Date(),
        updatedAt: new Date(),
      })
      .where(eq(knowledge.id, params.id))
      .returning();

    if (!item) {
      return NextResponse.json(
        {
          message: "Knowledge not found",
        },
        { status: 404 }
      );
    }

    return NextResponse.json({
      message: "Deleted successfully",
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