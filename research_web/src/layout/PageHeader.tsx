import { ChevronDown } from "lucide-react";
import { Menu, type MenuItem } from "../components/Menu";

type Props = {
  title: React.ReactNode;
  menu?: MenuItem[];                 // the "⌄" next to the title
  actions?: React.ReactNode;         // icons on the right ("+", "⋯")
  children?: React.ReactNode;        // anything between title and actions
};

/** The top line of every page card: "Title ⌄" on the left, actions on the right. One look for all pages. */
export function PageHeader({ title, menu, actions, children }: Props) {
  return (
    <header className="page-head">
      <h1 className="page-title">
        {menu?.length
          ? <Menu items={menu} className="page-title-button"><span className="page-title-text">{title}</span><ChevronDown size={16} /></Menu>
          : <span className="page-title-text">{title}</span>}
      </h1>
      {children}
      <span className="spacer" />
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}
