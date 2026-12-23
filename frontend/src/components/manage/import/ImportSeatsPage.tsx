/**
 * Staff page at /manage/import/officers: the officer seats of every import that wait for approval.
 */

import type React from "react";
import { Breadcrumbs } from "../../shell/Breadcrumbs";
import { OfficerApprovalList } from "./OfficerApprovalList";

/**
 * The officer seats that wait, across all imports.
 *
 * @returns The page.
 */
export const ImportSeatsPage: React.FC = () => (
  <div data-density="compact" className="mx-auto w-full max-w-[960px] py-6">
    <Breadcrumbs
      items={[{ label: "Import data", to: "/manage/import" }, { label: "Officer seats" }]}
    />
    <OfficerApprovalList headingLevel={1} />
  </div>
);
