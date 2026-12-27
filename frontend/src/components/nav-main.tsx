import {
  SidebarGroup,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from "@/components/ui/sidebar"
import { useTranslation } from "@/i18n"
import { Link } from "react-router"

type NavItem = {
  title: string
  url: string | null
  icon?: React.ReactNode
  isActive?: boolean
}

export function NavMain({ items }: { items: NavItem[] }) {
  const { t } = useTranslation()

  return (
    <SidebarGroup className="shrink-0 pt-3 pb-0 group-data-[collapsible=icon]:items-center">
      <nav aria-label={t("Primary navigation")}>
        <SidebarMenu className="gap-0.5">
          {items.map((item) => (
            <SidebarMenuItem key={item.title}>
              <SidebarMenuButton
                render={item.url ? <Link to={item.url} /> : undefined}
                disabled={item.url === null}
                className="border border-transparent data-active:font-semibold data-active:text-foreground data-active:hover:text-foreground motion-reduce:transition-none"
                aria-label={t(item.title)}
                isActive={item.isActive}
                tooltip={item.url ? t(item.title) : undefined}
                aria-current={item.isActive ? "page" : undefined}
              >
                {item.icon}
                <span>{t(item.title)}</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          ))}
        </SidebarMenu>
      </nav>
    </SidebarGroup>
  )
}
