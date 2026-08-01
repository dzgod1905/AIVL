"use client";

import { Badge, Button, Popconfirm, Space, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";

import { Knowledge } from "@/types/knowledge";

interface Props {
  loading: boolean;
  data: Knowledge[];

  page: number;
  pageSize: number;
  total: number;

  onPageChange: (page: number, pageSize: number) => void;

  onEdit: (item: Knowledge) => void;

  onDelete: (id: string) => void;
}

export default function KnowledgeTable({
  loading,
  data,
  page,
  pageSize,
  total,
  onPageChange,
  onEdit,
  onDelete,
}: Props) {
  const columns: ColumnsType<Knowledge> = [
    {
      title: "Agent",
      dataIndex: "agentType",
      width: 140,
    },

    {
      title: "Category",
      dataIndex: "category",

      render: (value: string[]) => (
        <>
          {value.map((x) => (
            <Tag key={x}>{x}</Tag>
          ))}
        </>
      ),
    },

    {
      title: "Action",
      dataIndex: "action",
      width: 200,
    },

    {
      title: "Description",
      dataIndex: "description",
    },

    {
      title: "Status",
      dataIndex: "isActive",

      width: 120,

      render: (value: boolean) =>
        value ? (
          <Badge status="success" text="Active" />
        ) : (
          <Badge status="error" text="Inactive" />
        ),
    },

    {
      title: "Action",

      width: 180,

      render: (_, record) => (
        <Space>
          <Button
            type="primary"
            onClick={() => onEdit(record)}
          >
            Edit
          </Button>

          <Popconfirm
            title="Delete this knowledge?"
            onConfirm={() => onDelete(record.id)}
          >
            <Button danger>
              Delete
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <Table
      rowKey="id"
      loading={loading}
      columns={columns}
      dataSource={data}
      pagination={{
        current: page,
        pageSize,
        total,
        showSizeChanger: true,
        showTotal: (total) => `Total ${total} items`,
        onChange: onPageChange,
      }}
    />
  );
}