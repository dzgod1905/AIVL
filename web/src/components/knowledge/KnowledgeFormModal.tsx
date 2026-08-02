"use client";

import { useEffect } from "react";

import { Button, Form, Input, Modal, Select, Switch } from "antd";

import { Knowledge } from "@/types/knowledge";

interface Props {
    open: boolean;

    loading?: boolean;

    knowledge?: Knowledge | null;

    onClose: () => void;

    onSubmit: (values: {
        agentType: string;
        category: string[];
        action: string;
        description: string;
        isActive: boolean;
    }) => void;
}

const AGENT_TYPES = [
    {
        label: "PLANNER",
        value: "PLANNER",
    },
];

const CATEGORIES = [
    {
        label: "STEP",
        value: "STEP",
    },
    {
        label: "EXPECTED",
        value: "EXPECTED",
    },
    {
        label: "PRECONDITION",
        value: "PRECONDITION",
    },
];

export default function KnowledgeFormModal({
    open,
    loading,
    knowledge,
    onClose,
    onSubmit,
}: Props) {
    const [form] = Form.useForm();

    useEffect(() => {
        if (!open) return;

        if (knowledge) {
            form.setFieldsValue({
                agentType: knowledge.agentType,
                category: knowledge.category,
                action: knowledge.action,
                description: knowledge.description,
                isActive: knowledge.isActive,
            });
        } else {
            form.resetFields();

            form.setFieldsValue({
                isActive: true,
                category: [],
            });
        }
    }, [knowledge, open, form]);

    return (
        <Modal
            open={open}
            title={knowledge ? "Edit Knowledge" : "Create Knowledge"}
            onCancel={onClose}
            footer={null}
            destroyOnClose
        >
            <Form layout='vertical' form={form} onFinish={onSubmit}>
                <Form.Item
                    label='Agent Type'
                    name='agentType'
                    rules={[
                        {
                            required: true,
                            message: "Please select agent type",
                        },
                    ]}
                >
                    <Select
                        placeholder='Select agent type'
                        options={AGENT_TYPES}
                    />
                </Form.Item>

                <Form.Item
                    label='Category'
                    name='category'
                    rules={[
                        {
                            required: true,
                            message: "Please select category",
                        },
                    ]}
                >
                    <Select
                        mode='multiple'
                        placeholder='Select category'
                        options={CATEGORIES}
                    />
                </Form.Item>

                <Form.Item
                    label='Action'
                    name='action'
                    rules={[
                        {
                            required: true,
                        },
                    ]}
                >
                    <Input />
                </Form.Item>

                <Form.Item label='Description' name='description'>
                    <Input.TextArea rows={4} />
                </Form.Item>

                <Form.Item
                    label='Active'
                    name='isActive'
                    valuePropName='checked'
                >
                    <Switch />
                </Form.Item>

                <Button
                    type='primary'
                    htmlType='submit'
                    loading={loading}
                    block
                >
                    {knowledge ? "Update" : "Create"}
                </Button>
            </Form>
        </Modal>
    );
}
