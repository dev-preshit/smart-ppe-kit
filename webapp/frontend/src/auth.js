import { createContext, useContext } from "react";

export const Auth = createContext(null);
export const useAuth = () => useContext(Auth);
export const can = (role, ...roles) => roles.includes(role);
