import { Link } from "react-router";
import { Empty, PageHeader } from "@/components/ui";

export default function NotFound() {
  return (
    <>
      <PageHeader title="Page not found" />
      <Empty title="Nothing lives at this address" action={<Link className="btn btn-primary" to="/">Go to the overview</Link>}>
        The link may be old, or the page was renamed.
      </Empty>
    </>
  );
}
