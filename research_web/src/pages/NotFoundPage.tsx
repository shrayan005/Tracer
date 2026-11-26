import { Link } from "react-router-dom";
import { PageHeader } from "../layout/PageHeader";

export function NotFoundPage() {
  return (
    <>
      <PageHeader title="Not found" />
      <div className="empty"><strong>This page doesn't exist</strong><Link to="/app" className="link-button">Back to the library</Link></div>
    </>
  );
}
