import type { ConsoleBrandProps, ConsoleNavProps } from "@lobehub/ui/dashboard";
import type { ReactNode } from "react";
import { Link } from "react-router";

type NavLinkProps = Parameters<NonNullable<ConsoleNavProps["renderLink"]>>[0];
type BrandLinkProps = Parameters<NonNullable<ConsoleBrandProps["renderLink"]>>[0];

export function renderNavLink(props: NavLinkProps): ReactNode {
  return (
    <Link
      to={props.href}
      aria-current={props["aria-current"]}
      aria-label={props["aria-label"]}
      className={props.className}
      data-active={props["data-active"] ? "true" : "false"}
      data-collapsed={props["data-collapsed"] ? "true" : "false"}
      data-indent={props["data-indent"]}
      title={props.title}
      onClick={props.onClick}
    >
      {props.children}
    </Link>
  );
}

export function renderBrandLink(props: BrandLinkProps): ReactNode {
  return (
    <Link
      to={props.href}
      aria-label={props["aria-label"]}
      className={props.className}
      onClick={props.onClick}
    >
      {props.children}
    </Link>
  );
}
