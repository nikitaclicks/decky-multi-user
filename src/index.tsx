import {
  ButtonItem,
  PanelSection,
  PanelSectionRow,
  staticClasses,
  Focusable,
  ConfirmModal,
  showModal,
  afterPatch,
  wrapReactType,
  ToggleField
} from "@decky/ui";
import { definePlugin, callable, routerHook, fetchNoCors } from "@decky/api";
import { FaUsers, FaUserCircle, FaSyncAlt } from "react-icons/fa";
import { useState, useEffect, useRef, ReactElement } from "react";

interface SteamUser {
  steamid: string;
  accountName: string;
  personaName: string;
  mostRecent: boolean;
  timestamp: number;
}

// Backend methods
const getUsers = callable<[], SteamUser[]>("get_users");
const getCurrentUser = callable<[], SteamUser | null>("get_current_user");
const getGameOwner = callable<[string], { last_owner?: string; installed_by?: string } | null>("get_game_owner");
const getLocalOwners = callable<[string], string[]>("get_local_owners");
const switchUser = callable<[string, string, string?, boolean?], { success: boolean; error?: string }>("switch_user");

// Check for pending game launch - called when frontend loads
const triggerPendingLaunch = callable<[], void>("trigger_pending_launch");

// Restore the user's "ask which account at startup" setting after a switch
const getChooserRestore = callable<[], string | null>("get_user_chooser_restore");
const clearChooserRestore = callable<[], boolean>("clear_user_chooser_restore");

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

// `always_show_user_chooser` is CMsgClientSettings field 20 (bool):
// 0xA0 0x01 0x00 -> "oAEA" (off), 0xA0 0x01 0x01 -> "oAEB" (on).
async function restoreUserChooserIfNeeded() {
  // Injection can precede either the final login or the Steam settings API.
  for (let attempt = 0; attempt < 120; attempt++) {
    try {
      const value = await getChooserRestore();
      if (value === null) return;
      const settings = (globalThis as any).SteamClient?.Settings;
      if ((value === "0" || value === "1") && settings?.SetSetting) {
        const ok = await settings.SetSetting(value === "1" ? "oAEB" : "oAEA");
        if (ok !== false && await clearChooserRestore()) return;
      }
    } catch (e) {
      console.error("[MultiUser] Failed to restore AlwaysShowUserChooser:", e);
    }
    await sleep(1000);
  }
  console.warn("[MultiUser] Gave up restoring AlwaysShowUserChooser");
}

// Settings management
const getSetting = callable<[string, any], any>("get_setting");
const setSetting = callable<[string, any], boolean>("set_setting");

// Settings keys
const SETTING_SHOW_CONFIRMATION = "show_switch_confirmation";
const SETTING_SWITCH_OFFLINE = "switch_offline";

function Content() {
  const [users, setUsers] = useState<SteamUser[]>([]);
  const [currentUser, setCurrentUser] = useState<SteamUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorHeader, setErrorHeader] = useState<string | null>(null);
  const [switching, setSwitching] = useState(false);
  const [showConfirmation, setShowConfirmation] = useState(true);
  const [switchOffline, setSwitchOffline] = useState(true);

  const loadUsers = async () => {
    setLoading(true);
    setErrorHeader(null);
    try {
      const [usersData, currentUserData, confirmationSetting, offlineSetting] = await Promise.all([
        getUsers(),
        getCurrentUser(),
        getSetting(SETTING_SHOW_CONFIRMATION, true),
        getSetting(SETTING_SWITCH_OFFLINE, true)
      ]);
      setUsers(usersData || []);
      setCurrentUser(currentUserData);
      setShowConfirmation(confirmationSetting !== false);
      setSwitchOffline(offlineSetting !== false);
    } catch (error: any) {
      console.error("[MultiUser] Error loading users:", error);
      setErrorHeader(error?.message || "Failed to load users");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadUsers();
  }, []);

  const doSwitch = async (user: SteamUser, disableConfirmation?: boolean) => {
    setSwitching(true);
    try {
      // If user chose "Don't ask again", save the setting
      if (disableConfirmation) {
        await setSetting(SETTING_SHOW_CONFIRMATION, false);
        setShowConfirmation(false);
      }
      const result = await switchUser(user.steamid, user.accountName, undefined, switchOffline);
      if (result.success) {
        await loadUsers();
      } else {
        setErrorHeader(result.error || "Switch failed");
      }
    } catch (error) {
      console.error("[MultiUser] Error switching user:", error);
    } finally {
      setSwitching(false);
    }
  };

  const handleSwitchUser = async (user: SteamUser) => {
    if (user.steamid === currentUser?.steamid) {
      return;
    }

    // Skip confirmation if disabled
    if (!showConfirmation) {
      doSwitch(user);
      return;
    }

    showModal(
      <ConfirmModal
        strTitle="Switch User"
        strDescription={`Switch to ${user.personaName}? Steam will restart${switchOffline ? " and switch to offline" : ""}.`}
        strOKButtonText="Switch"
        strCancelButtonText="Cancel"
        onOK={() => doSwitch(user)}
        onCancel={() => {}}
      >
        <Focusable style={{ marginTop: "16px", display: "flex", alignItems: "center", gap: "8px" }}>
          <input 
            type="checkbox" 
            id="dontAskAgain"
            style={{ width: "20px", height: "20px" }}
            onChange={(e) => {
              if (e.target.checked) {
                setSetting(SETTING_SHOW_CONFIRMATION, false);
                setShowConfirmation(false);
              }
            }}
          />
          <label htmlFor="dontAskAgain" style={{ opacity: 0.8, fontSize: "13px" }}>
            Don't ask again
          </label>
        </Focusable>
      </ConfirmModal>
    );
  };

  const handleToggleConfirmation = async (checked: boolean) => {
    await setSetting(SETTING_SHOW_CONFIRMATION, checked);
    setShowConfirmation(checked);
  };

  const handleToggleOffline = async (checked: boolean) => {
    await setSetting(SETTING_SWITCH_OFFLINE, checked);
    setSwitchOffline(checked);
  };

  if (loading) {
    return (
      <PanelSection title="Account Management">
        <PanelSectionRow>
          <div style={{ display: "flex", justifyContent: "center", padding: "20px" }}>
            Loading users...
          </div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  if (errorHeader) {
    return (
      <PanelSection title="Account Management">
        <PanelSectionRow>
          <div style={{ color: "red", marginBottom: "10px" }}>Error: {errorHeader}</div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={loadUsers}>
            Retry
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  // Filter out current user from the switch list
  const otherUsers = users.filter(u => u.steamid !== currentUser?.steamid);

  return (
    <PanelSection title="Accounts">
      {currentUser && (
        <PanelSectionRow>
          <div style={{ display: "flex", alignItems: "center", gap: "8px", padding: "8px", backgroundColor: "rgba(76, 175, 80, 0.1)", borderRadius: "4px", border: "1px solid rgba(76, 175, 80, 0.3)" }}>
            <FaUserCircle size={20} style={{ color: "#4CAF50" }} />
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: "bold" }}>{currentUser.personaName}</div>
              <div style={{ fontSize: "0.8em", opacity: 0.6 }}>@{currentUser.accountName}</div>
            </div>
            <div style={{ fontSize: "0.75em", color: "#4CAF50", fontWeight: "bold" }}>ACTIVE</div>
          </div>
        </PanelSectionRow>
      )}

      {otherUsers.length > 0 && (
        <>
          <PanelSectionRow>
            <div style={{ fontSize: "0.85em", opacity: 0.7, marginTop: "8px", marginBottom: "4px" }}>
              Switch to:
            </div>
          </PanelSectionRow>
          <Focusable style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
            {otherUsers.map((user) => (
              <ButtonItem
                key={user.steamid}
                layout="below"
                disabled={switching}
                onClick={() => handleSwitchUser(user)}
              >
                <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                  <FaUsers size={14} />
                  <div style={{ flex: 1 }}>
                    <div>{user.personaName}</div>
                    <div style={{ fontSize: "0.8em", opacity: 0.6 }}>@{user.accountName}</div>
                  </div>
                </div>
              </ButtonItem>
            ))}
          </Focusable>
        </>
      )}

      {users.length === 0 && (
        <PanelSectionRow>
          <div style={{ opacity: 0.6, fontSize: "0.9em" }}>No users found</div>
        </PanelSectionRow>
      )}

      <PanelSectionRow>
        <ButtonItem
          layout="below"
          disabled={loading}
          onClick={loadUsers}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "8px", justifyContent: "center" }}>
            <FaSyncAlt size={14} />
            Refresh
          </div>
        </ButtonItem>
      </PanelSectionRow>

      <PanelSectionRow>
        <ToggleField
          label="Confirm before switching"
          description="Show confirmation dialog when switching accounts"
          checked={showConfirmation}
          onChange={handleToggleConfirmation}
        />
      </PanelSectionRow>

      <PanelSectionRow>
        <ToggleField
          label="Switch offline safely"
          description="Log in online first, then restart offline; roll back online if it fails"
          checked={switchOffline}
          onChange={handleToggleOffline}
        />
      </PanelSectionRow>
    </PanelSection>
  );
}

const OwnerLabel = ({ appId }: { appId: string; [key: string]: unknown }) => {
  const [ownerName, setOwnerName] = useState<string | null>(null);
  const [targetId, setTargetId] = useState<string | null>(null);
  const [targetName, setTargetName] = useState<string | null>(null);
  const [targetAccountName, setTargetAccountName] = useState<string | null>(null);
  const [localPlayers, setLocalPlayers] = useState<string[]>([]);
  const [shouldShow, setShouldShow] = useState<boolean>(false);
  const [showConfirmation, setShowConfirmation] = useState<boolean>(true);
  const [switchOffline, setSwitchOffline] = useState<boolean>(true);
  const [isSwitching, setIsSwitching] = useState<boolean>(false);
  const switchRequested = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    const fetchOwner = async () => {
      try {
        setShouldShow(false);
        const [ownerData, currentUser, allUsers, localOwnersIds, confirmSetting, offlineSetting] = await Promise.all([
            getGameOwner(appId),
            getCurrentUser(),
            getUsers(),
            getLocalOwners(appId),
            getSetting(SETTING_SHOW_CONFIRMATION, true),
            getSetting(SETTING_SWITCH_OFFLINE, true)
        ]);

        setShowConfirmation(confirmSetting !== false);
        setSwitchOffline(offlineSetting !== false);

        const appIdNumber = Number(appId);

        // --- Determine the current user's actual license status from the Steam client ---
        // appmanifest's LastOwner and localconfig's PlayTime are stale signals: they
        // change whenever ANY local user launches or has ever played the game, so they
        // cannot tell "owns the license" apart from "played once via family sharing".
        // appDetailsStore knows the real answer for the currently logged-in user.
        let canPlayWithOwnLicense = false;
        let details: any = null;
        if (!Number.isNaN(appIdNumber)) {
            // Details may not be loaded yet right after opening the page; retry briefly.
            for (let attempt = 0; attempt < 6; attempt++) {
                if (signal.aborted) return;
                details = (window.appDetailsStore as any)?.GetAppDetails?.(appIdNumber) ?? null;
                if (details) break;
                await new Promise((resolve) => setTimeout(resolve, 300));
            }
        }
        if (details) {
            // bIsSubscribedTo: current user holds a license (own or borrowed).
            // EAppOwnershipFlags.Borrowed == 32: the license is borrowed via family sharing.
            const borrowedFlag = 32;
            canPlayWithOwnLicense = !!details.bIsSubscribedTo && !(details.eAppOwnershipFlags & borrowedFlag);
        }

        // --- Find the real license owner(s) ---
        // SteamClient.FamilySharing.GetAvailableLenders returns the steamids of the
        // accounts that actually own this game's license (can lend it out).
        let lenderIds: string[] = [];
        try {
            const lenders: Array<{ steamid: string }> = Number.isNaN(appIdNumber)
                ? []
                : await (SteamClient as any)?.FamilySharing?.GetAvailableLenders?.(appIdNumber) ?? [];
            lenderIds = (lenders || []).map((l) => String(l.steamid));
        } catch {
            lenderIds = [];
        }

        if (signal.aborted) return;

        const otherLocalPlayers: SteamUser[] = [];
        let firstOtherLocalPlayer: SteamUser | null = null;
        for (const id of localOwnersIds || []) {
            const user = allUsers.find(u => u.steamid === id);
            if (user) {
                if (currentUser && user.steamid === currentUser.steamid) continue;
                otherLocalPlayers.push(user);
                if (!firstOtherLocalPlayer) {
                    firstOtherLocalPlayer = user;
                }
            }
        }

        // Candidate targets, in priority order:
        // 1. A local account that actually owns the license (from family sharing data)
        // 2. appmanifest LastOwner - only useful if it is NOT the current user
        //    (it flips to whoever launched the game last, borrowed or not)
        // 3. The account that installed the game
        // 4. Another local account that has played this game
        let target: SteamUser | null =
            lenderIds
                .map((id) => allUsers.find((u) => u.steamid === id))
                .find((u): u is SteamUser => !!u && (!currentUser || u.steamid !== currentUser.steamid)) ?? null;

        if (!target) {
            const lastOwnerId = ownerData?.last_owner;
            if (lastOwnerId && (!currentUser || lastOwnerId !== currentUser.steamid)) {
                target = allUsers.find((u) => u.steamid === lastOwnerId) ?? null;
            }
        }

        if (!target) {
            const installedById = ownerData?.installed_by;
            if (installedById && (!currentUser || installedById !== currentUser.steamid)) {
                target = allUsers.find((u) => u.steamid === installedById) ?? null;
            }
        }

        if (!target) {
            target = firstOtherLocalPlayer;
        }

        // Show the switcher whenever the current user does not hold their own license
        // for this game (no license at all, or borrowing it via family sharing) and we
        // found another local account to switch to. Previously this was hidden if the
        // current user had ever played the game or happened to be the manifest's
        // LastOwner, which incorrectly suppressed the button in those cases.
        if (canPlayWithOwnLicense || !target) return;

        // Info line: display name for the license owner
        const ownerIdForDisplay = lenderIds.find((id) => (!currentUser || id !== currentUser.steamid) && allUsers.some((u) => u.steamid === id))
            ?? ownerData?.last_owner
            ?? target.steamid;
        let licenseOwnerDisplayName: string;
        if (currentUser && ownerIdForDisplay === currentUser.steamid) {
            licenseOwnerDisplayName = "You";
        } else {
            const localUser = allUsers.find((u) => u.steamid === ownerIdForDisplay);
            if (localUser) {
                licenseOwnerDisplayName = localUser.personaName;
            } else {
                licenseOwnerDisplayName = ownerIdForDisplay;
                // Try to resolve a remote owner's persona name
                fetchNoCors(`https://steamcommunity.com/profiles/${ownerIdForDisplay}/?xml=1`)
                    .then(async res => {
                        if (signal.aborted) return;
                        if (res.ok) {
                            const text = await res.text();
                            const nameMatch = text.match(/<steamID><!\[CDATA\[(.*?)\]\]><\/steamID>/) || text.match(/<steamID>(.*?)<\/steamID>/);
                            if (nameMatch && nameMatch[1]) {
                                 const newName = nameMatch[1];
                                 setOwnerName(prev => prev?.startsWith('7656') ? newName : prev);
                            }
                        }
                    })
                    .catch(() => {});
            }
        }

        if (licenseOwnerDisplayName === "Unknown") return;

        setOwnerName(licenseOwnerDisplayName);
        setLocalPlayers(otherLocalPlayers.map((u) => u.personaName));
        setTargetId(target.steamid);
        setTargetName(target.personaName);
        setTargetAccountName(target.accountName);
        setShouldShow(true);

      } catch (e) {
        setShouldShow(false);
      }
    };
    fetchOwner();
    return () => controller.abort();
  }, [appId]);

  const handleOwnerClick = () => {
      if (!targetId || !targetName || !targetAccountName || switchRequested.current) return;
      // Controller activation and a click can arrive before React renders again.
      switchRequested.current = true;
      const doSwitchAndPlay = async () => {
        setIsSwitching(true);
        try {
          const result = await switchUser(targetId, targetAccountName, appId, switchOffline);
          if (!result.success) console.error("[MultiUser] Switch failed:", result.error);
        } catch (e) {
          console.error("[MultiUser] Switch exception:", e);
        } finally {
          switchRequested.current = false;
          setIsSwitching(false);
        }
      };

      if (!showConfirmation) {
        doSwitchAndPlay();
        return;
      }
      
      showModal(
        <ConfirmModal
            strTitle="Switch Account"
            strDescription={`Switch to ${targetName} to play this game? Steam will restart${switchOffline ? " and switch to offline" : ""}, then launch the game.`}
            strOKButtonText="Switch User & Play"
            strCancelButtonText="Cancel"
            onOK={() => doSwitchAndPlay()}
            onCancel={() => { switchRequested.current = false; }}
        >
          <Focusable style={{ marginTop: "16px", display: "flex", alignItems: "center", gap: "8px" }}>
            <input 
              type="checkbox" 
              id="dontAskAgainGame"
              style={{ width: "20px", height: "20px" }}
              onChange={(e) => {
                if (e.target.checked) {
                  setSetting(SETTING_SHOW_CONFIRMATION, false);
                  setShowConfirmation(false);
                }
              }}
            />
            <label htmlFor="dontAskAgainGame" style={{ opacity: 0.8, fontSize: "13px" }}>
              Don't ask again
            </label>
          </Focusable>
        </ConfirmModal>
      );
  };

  if (!shouldShow) return null;

  // Full-width row with button and info text
  if (isSwitching) {
    return (
      <div style={{ 
        display: "flex", 
        alignItems: "center", 
        justifyContent: "center",
        gap: "12px",
        padding: "14px 12px",
        backgroundColor: "#23262e",
        borderRadius: "4px",
        marginBottom: "8px",
        transition: "opacity 0.2s ease-in"
      }}>
        <FaSyncAlt size={16} style={{ animation: "spin 1s linear infinite" }} />
        <span style={{ fontSize: "14px", fontWeight: "500" }}>
          Switching to {targetName}... Please wait
        </span>
      </div>
    );
  }

  return (
    <div style={{ 
      display: "flex", 
      alignItems: "center", 
      gap: "16px",
      padding: "10px 12px",
      backgroundColor: "#23262e",
      borderRadius: "4px",
      marginBottom: "8px",
      transition: "opacity 0.2s ease-in"
    }}>
      {/* Switch & Play Button */}
      {targetId && (
        <Focusable onActivate={handleOwnerClick}>
          <div
            onClick={(event) => {
              event.stopPropagation();
              handleOwnerClick();
            }}
            onMouseEnter={(e) => e.currentTarget.style.backgroundColor = "#2b5a83"}
            onMouseLeave={(e) => e.currentTarget.style.backgroundColor = "#1a9fff"}
            style={{
              padding: "8px 16px",
              backgroundColor: "#1a9fff",
              borderRadius: "2px",
              display: "inline-flex",
              alignItems: "center",
              gap: "6px",
              cursor: "pointer",
              fontWeight: "500",
              color: "white",
              fontSize: "14px",
              lineHeight: "20px",
              textTransform: "uppercase",
              letterSpacing: "0.5px",
              whiteSpace: "nowrap"
            }}
          >
            <FaUsers size={14} />
            Switch User & Play
          </div>
        </Focusable>
      )}
      
      {/* Info text - always visible */}
      <div style={{ 
        display: "flex", 
        gap: "8px", 
        alignItems: "center",
        fontSize: "13px",
        flex: 1,
        opacity: 0.85
      }}>
        <FaUserCircle size={14} style={{ opacity: 0.6 }} />
        <span>
          <span style={{ color: "#1a9fff", fontWeight: "500" }}>{targetName}</span>
          <span style={{ opacity: 0.6 }}>'s account</span>
          {ownerName !== targetName && (
            <span>
              <span style={{ opacity: 0.6 }}> • licensed to </span>
              <span style={{ fontWeight: "500" }}>{ownerName}</span>
            </span>
          )}
          {localPlayers.length > 0 && localPlayers[0] !== targetName && (
            <span>
              <span style={{ opacity: 0.6 }}> • played by </span>
              <span style={{ color: "#4CAF50" }}>{localPlayers.join(", ")}</span>
            </span>
          )}
        </span>
      </div>
    </div>
  );
};

const wrappedTypeCache = new WeakMap<object, ReactElement["type"]>();

const injectOwnerLabel = (ret2: ReactElement, appIdStr: string) => {
    const ret2Props = ret2.props as { children?: Array<{ props?: { children?: { props?: { children?: ReactElement[] } } } }> };
    const componentToSplice = ret2Props.children?.[1]?.props?.children?.props?.children;
    
    if (!componentToSplice || !Array.isArray(componentToSplice)) return ret2;
    
    const spliceIndex = componentToSplice?.findIndex(
        (child: any) => child?.props?.childFocusDisabled !== undefined && child?.props?.children?.props?.overview !== undefined
    );
    
    const existingIndex = componentToSplice?.findIndex((child: any) =>
        child?.type === OwnerLabel || child?.props?._source === "decky-multi-user"
    );

    const component = <OwnerLabel key={appIdStr} appId={appIdStr} _source="decky-multi-user" />;

    if (existingIndex !== -1) {
        const existing = componentToSplice[existingIndex] as any;
        if (existing?.key === appIdStr) return ret2;
        componentToSplice[existingIndex] = component;
    } else if (spliceIndex > -1) {
        componentToSplice.splice(Math.max(0, spliceIndex), 0, component);
    } else {
        if (componentToSplice && Array.isArray(componentToSplice)) {
            componentToSplice.unshift(component);
        }
    }
    return ret2;
};

const patchAppPage = () => {
    if (!routerHook) {
        return undefined;
    }
    
    return routerHook.addPatch(
        '/library/app/:appid',
        (props: { path: string; children: ReactElement }) => {
            let renderAppId: string | null = null;

            afterPatch(
                props.children.props,
                'renderFunc',
                (_: Record<string, unknown>[], ret1: ReactElement) => {
                     const ret1Props = ret1.props as { children?: { props?: { overview?: { appid?: string | number } } } };
                     const overview = ret1Props.children?.props?.overview;
                     const appId = overview?.appid;
                     if (!appId) return ret1;

                     renderAppId = appId.toString();

                     const childrenEl = (ret1.props as { children: ReactElement }).children;
                     const origType = childrenEl.type;

                     if (typeof origType === 'object' && origType !== null) {
                         let wrappedType = wrappedTypeCache.get(origType);
                         if (!wrappedType) {
                             wrapReactType(childrenEl);
                             wrappedType = childrenEl.type;
                             wrappedTypeCache.set(origType, wrappedType);
                             
                             afterPatch(
                                 wrappedType,
                                 'type',
                                 (_1: Record<string, unknown>[], ret2: ReactElement) => {
                                     return injectOwnerLabel(ret2, renderAppId!);
                                 }
                             );
                         } else {
                             childrenEl.type = wrappedType;
                         }
                     } else {
                         wrapReactType(childrenEl);
                         afterPatch(
                             childrenEl.type,
                             'type',
                             (_1: Record<string, unknown>[], ret2: ReactElement) => {
                                 return injectOwnerLabel(ret2, renderAppId!);
                             }
                         );
                     }
                     return ret1;
                }
            );
            return props;
        }
    );
};

export default definePlugin(() => {
  // Check for pending game launch immediately when plugin loads (after Steam restart)
  triggerPendingLaunch().catch(e => console.error("[MultiUser] Pending launch check failed:", e));

  // Restore the account chooser preference saved by the last switch.
  restoreUserChooserIfNeeded().catch(e => console.error("[MultiUser] Chooser restore failed:", e));

  // Inject CSS animation for spinning icon
  const styleId = "decky-multi-user-styles";
  if (!document.getElementById(styleId)) {
    const style = document.createElement("style");
    style.id = styleId;
    style.textContent = `
      @keyframes spin {
        from { transform: rotate(0deg); }
        to { transform: rotate(360deg); }
      }
    `;
    document.head.appendChild(style);
  }

  let libraryAppPagePatch: any;
  let patchInterval: number | null = null;
  
  const tryPatch = () => {
      if (routerHook) {
          try {
              libraryAppPagePatch = patchAppPage();
              if (libraryAppPagePatch) {
                return true;
              }
          } catch (e) {
              console.error("[MultiUser] Failed to patch app page", e);
          }
      }
      return false;
  };

  setTimeout(() => {
     if (!tryPatch()) {
        // @ts-ignore
        patchInterval = setInterval(() => {
            if (tryPatch()) {
                if (patchInterval) clearInterval(patchInterval);
                patchInterval = null;
            }
        }, 1000);
     }
  }, 1000);

  return {
    // The name shown in various decky menus
    name: "Quick User Switcher",
    // The element displayed at the top of your plugin's menu
    titleView: <div className={staticClasses.Title}>Quick User Switcher</div>,
    // The content of your plugin's menu
    content: <Content />,
    // The icon displayed in the plugin list
    icon: <FaUsers />,
    // The function triggered when your plugin unloads
    onDismount() {
        if (patchInterval) clearInterval(patchInterval);
        
        // Remove injected styles
        const styleEl = document.getElementById("decky-multi-user-styles");
        if (styleEl) styleEl.remove();
        
        if (libraryAppPagePatch) {
            // @ts-ignore
            routerHook.removePatch(
                '/library/app/:appid',
                libraryAppPagePatch
            );
        }
    },
  };
});
