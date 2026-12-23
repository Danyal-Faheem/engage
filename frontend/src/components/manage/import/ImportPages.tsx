/**
 * The import pages at /manage/import, in one file that the app loads only when campus staff open
 * one of them. Students never download it.
 */

import type React from "react";
import { Route, Routes, useParams } from "react-router-dom";
import { NotFoundPage } from "../../common/NotFoundPage";
import { ImportBatchPage } from "./ImportBatchPage";
import { ImportListPage } from "./ImportListPage";
import { ImportSeatsPage } from "./ImportSeatsPage";
import { ImportUploadPage } from "./ImportUploadPage";

/**
 * One import. The key gives each import its own state, such as the page of rows.
 *
 * @returns The page of the import in the address.
 */
const ImportBatchRoute: React.FC = () => {
  const { batchId = "" } = useParams();
  return <ImportBatchPage key={batchId} batchId={batchId} />;
};

/**
 * Routes of the import pages.
 *
 * @returns The page for the address.
 */
export const ImportPages: React.FC = () => (
  <Routes>
    <Route index element={<ImportListPage />} />
    <Route path="new" element={<ImportUploadPage />} />
    <Route path="officers" element={<ImportSeatsPage />} />
    <Route path=":batchId" element={<ImportBatchRoute />} />
    <Route path="*" element={<NotFoundPage />} />
  </Routes>
);
