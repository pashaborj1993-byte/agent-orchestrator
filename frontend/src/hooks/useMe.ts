import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { api, ApiError, setOnSignedOut, type Me } from "../api/client";
import { keys } from "./cache";

/** The signed-in user, `null` when nobody is signed in, `undefined` while we don't know. */
export function useMe() {
  const qc = useQueryClient();
  useEffect(() => setOnSignedOut(() => signedOut(qc)), [qc]);
  return useQuery<Me | null>({
    queryKey: keys.me,
    queryFn: () =>
      api.me().catch((err) => {
        if (err instanceof ApiError && err.status === 401) return null;
        throw err;
      }),
  });
}

/** Drop everything the last user saw before the sign-in page shows. */
export function signedOut(qc: QueryClient) {
  qc.removeQueries({ queryKey: keys.list });
  qc.setQueryData(keys.me, null);
}
