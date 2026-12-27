import { useContext } from "react"
import { UNSAFE_DataRouterContext, useBlocker } from "react-router"

import { getAccessToken } from "@/api/session"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import { useTranslation } from "@/i18n"

function ConfirmNavigation({ isBusy }: { isBusy: boolean }) {
  const { t } = useTranslation()
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    // Logout and authenticated 401s clear the token before redirecting.
    if (!getAccessToken()) return false
    return currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search
  })
  if (blocker.state !== "blocked") return null
  return (
    <Dialog open onOpenChange={open => { if (!open) blocker.reset() }}>
      <DialogContent overlayClassName="z-[130]" className="z-[131] max-w-sm" forceRenderOverlay>
        <DialogTitle>{t("Discard unsaved changes?")}</DialogTitle>
        <DialogDescription>{t("Your unsaved changes will be lost.")}</DialogDescription>
        <DialogFooter>
          <Button variant="outline" onClick={blocker.reset}>{t("Keep editing")}</Button>
          <Button variant="destructive" disabled={isBusy} onClick={blocker.proceed}>{t("Discard changes")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function SkillNavigationGuard({ isBusy }: { isBusy: boolean }) {
  // useBlocker requires a data router. The editor also supports stand-alone and MemoryRouter hosts.
  const dataRouter = useContext(UNSAFE_DataRouterContext)
  return dataRouter ? <ConfirmNavigation isBusy={isBusy} /> : null
}
