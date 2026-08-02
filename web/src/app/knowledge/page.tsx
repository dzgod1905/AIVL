"use client";

import { useEffect, useState } from "react";
import { Button, Input, message, Space } from "antd";
import KnowledgeTable from "@/components/knowledge/KnowledgeTable";
import {
    createKnowledge,
    deleteKnowledge,
    getKnowledge,
    updateKnowledge,
} from "@/services/knowledge.service";
import { Knowledge } from "@/types/knowledge";
import KnowledgeFormModal from "@/components/knowledge/KnowledgeFormModal";

export default function KnowledgePage() {
    const [loading, setLoading] = useState(false);
    const [data, setData] = useState<Knowledge[]>([]);
    const [page, setPage] = useState(1);
    const [pageSize, setPageSize] = useState(10);
    const [total, setTotal] = useState(0);
    const [keyword, setKeyword] = useState("");
    const [open, setOpen] = useState(false);
    const [saving, setSaving] = useState(false);
    const [editing, setEditing] = useState<Knowledge | null>(null);

    async function handleSubmit(values: any) {
        setSaving(true);

        try {
            if (editing) {
                await updateKnowledge(editing.id, values);

                message.success("Updated");
            } else {
                await createKnowledge(values);

                message.success("Created");
            }

            setOpen(false);

            setEditing(null);

            fetchData();
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete(id: string) {
        await deleteKnowledge(id);

        message.success("Deleted");

        fetchData();
    }

    async function fetchData() {
        setLoading(true);

        try {
            const res = await getKnowledge({
                page,
                pageSize,
                keyword,
            });

            setData(res.data);

            setTotal(res.pagination.total);
        } finally {
            setLoading(false);
        }
    }

    useEffect(() => {
        fetchData();
    }, [page, pageSize]);

    return (
        <div
            style={{
                padding: 24,
            }}
        >
            <Space
                style={{
                    marginBottom: 20,
                }}
            >
                <Input.Search
                    placeholder='Search...'
                    allowClear
                    enterButton
                    onSearch={() => {
                        setPage(1);

                        fetchData();
                    }}
                    onChange={(e) => setKeyword(e.target.value)}
                />

                <Button
                    type='primary'
                    onClick={() => {
                        setEditing(null);

                        setOpen(true);
                    }}
                >
                    Create
                </Button>
            </Space>

            <KnowledgeTable
                loading={loading}
                data={data}
                page={page}
                pageSize={pageSize}
                total={total}
                onPageChange={(page, pageSize) => {
                    setPage(page);

                    setPageSize(pageSize);
                }}
                onEdit={(item) => {
                    setEditing(item);

                    setOpen(true);
                }}
                onDelete={handleDelete}
            />

            <KnowledgeFormModal
                open={open}
                loading={saving}
                knowledge={editing}
                onClose={() => {
                    setOpen(false);

                    setEditing(null);
                }}
                onSubmit={handleSubmit}
            />
        </div>
    );
}
