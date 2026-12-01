/**
 * React Query hook for uploading club logo and cover images.
 */

import { useMutation } from "@tanstack/react-query";
import { api } from "../lib/api";

/**
 * Uploads one image and resolves to the stored asset. The asset is not attached to a club until
 * the club is saved with its id.
 *
 * @returns Mutation whose variables are the multipart body from `mediaUploadForm`.
 */
export function useUploadMedia() {
  return useMutation({
    mutationFn: (form: FormData) => api.media.upload(form),
  });
}
