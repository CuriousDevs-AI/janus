"use client";

import { hrRequest } from "@/lib/stores/hr-server-sync";

/** Files of HR records live on the server (/v1/hr/files), which decides who may open each. */
export const MAX_HR_FILE = 5 * 1024 * 1024;
export const HR_FILE_TYPES = "image/*,.pdf,.docx,.txt,.md";

/** A phone photo of a receipt is often larger than the limit: it is made smaller, still easy to read. */
async function smaller(file: File): Promise<File> {
  if (file.size <= 1024 * 1024 || !file.type.startsWith("image/") || file.type === "image/gif") return file;
  const picture = await createImageBitmap(file).catch(() => null);
  if (!picture) return file;
  const scale = Math.min(1, 2400 / Math.max(picture.width, picture.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(picture.width * scale);
  canvas.height = Math.round(picture.height * scale);
  const pen = canvas.getContext("2d");
  if (!pen) return file;
  pen.fillStyle = "#fff"; // A see-through picture would turn black as a JPEG.
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.drawImage(picture, 0, 0, canvas.width, canvas.height);
  picture.close();
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
  return blob && blob.size < file.size ? new File([blob], file.name.replace(/\.\w+$/, "") + ".jpg", { type: "image/jpeg" }) : file;
}

/** Uploads a file for a record and returns its key. Throws, in plain words, when it was not kept. */
export async function uploadHrFile(kind: "expense" | "document" | "tax_declaration", recordId: string, employeeId: string, picked: File) {
  const file = await smaller(picked);
  if (file.size > MAX_HR_FILE) throw new Error("Choose a file up to 5 MB.");
  const body = new FormData();
  body.set("subject", employeeId);
  body.set("file", file, file.name);
  return hrRequest<{ key: string; name: string; mime: string; size: number }>(`files/${kind}/${encodeURIComponent(recordId)}`, { method: "POST", body });
}

export const hrFileUrl = (key: string) => `/api/backend/hr/files/${key}`;
