import {
  SidebarGroup,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar"
import { useTranslation } from "@/i18n"
import { SquarePenIcon } from "lucide-react"
import { Link } from "react-router"

type NavItem = {
  title: string
  url: string
  icon?: React.ReactNode
  isActive?: boolean
  newChat?: boolean
}

export function NavMain({ items }: { items: NavItem[] }) {
  const { t } = useTranslation()
  const { open } = useSidebar()

  return (
    <SidebarGroup className="shrink-0 pt-3 pb-0 group-data-[collapsible=icon]:items-center">
      <nav aria-label={t("Primary navigation")}>
        <SidebarMenu className="gap-0.5">
          {items.map((item) => (
            <SidebarMenuItem key={item.title}>
              <SidebarMenuButton
                render={
                  <Link to={item.url} />
                }
                aria-label={t(item.title)}
                isActive={item.isActive}
                tooltip={t(item.title)}
                aria-current={item.isActive ? "page" : undefined}
              >
                {item.icon}
                <span>{t(item.title)}</span>
              </SidebarMenuButton>
              {item.newChat && open && (
                <SidebarMenuAction
                  render={<Link to="/" />}
                  showOnHover
                  aria-label={t("New chat")}
                  title={t("New chat")}
                  className="right-0.5 size-7 data-[sidebar=menu-action]:top-0.5 pointer-coarse:opacity-100"
                >
                  <SquarePenIcon />
                </SidebarMenuAction>
              )}
            </SidebarMenuItem>
          ))}
          {!open && (
            <SidebarMenuItem>
              <SidebarMenuButton
                render={<Link to="/" />}
                aria-label={t("New chat")}
                tooltip={t("New chat")}
              >
                <SquarePenIcon />
              </SidebarMenuButton>
            </SidebarMenuItem>
          )}
        </SidebarMenu>
      </nav>
    </SidebarGroup>
  )
}
