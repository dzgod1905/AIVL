import axios from "axios";
import { Knowledge, PaginationResponse } from "@/types/knowledge";

const BASE = "/api/knowledge";

export async function getKnowledge(params: {
  page: number;
  pageSize: number;
  keyword?: string;
}) {
  const { data } = await axios.get<PaginationResponse<Knowledge>>(BASE, {
    params,
  });

  return data;
}

export async function createKnowledge(body: Partial<Knowledge>) {
  const { data } = await axios.post(BASE, body);

  return data;
}

export async function updateKnowledge(
  id: string,
  body: Partial<Knowledge>
) {
  const { data } = await axios.put(`${BASE}/${id}`, body);

  return data;
}

export async function deleteKnowledge(id: string) {
  await axios.delete(`${BASE}/${id}`);
}

export async function getKnowledgeDetail(id: string) {
  const { data } = await axios.get<Knowledge>(`${BASE}/${id}`);

  return data;
}