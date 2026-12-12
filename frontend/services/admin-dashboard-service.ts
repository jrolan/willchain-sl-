import { apiRequest } from "@/services/auth-service";
import type { AdminBlockchainRecord, AdminWillRecord } from "@/types/admin-dashboard";

export const getAdminWills = () =>
  apiRequest<{ data: { count: number; wills: AdminWillRecord[] } }>("/wills/admin/directory/");

export const getAdminBlockchainRecords = () =>
  apiRequest<{ data: { count: number; records: AdminBlockchainRecord[] } }>(
    "/workflow/admin/blockchain-records/",
  );
