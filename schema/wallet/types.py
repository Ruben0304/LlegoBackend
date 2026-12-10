"""Tipo de saldo que solo conservan UserType y BranchType por compatibilidad.

La wallet se eliminó del backend (sin saldo, transferencias, retiros ni historial). Los campos
`wallet` y `walletStatus` de los tipos GraphQL siguen existiendo, marcados como obsoletos, porque
las apps ya publicadas los piden dentro de sus fragmentos de `me` y de sucursal; quitarlos rompería
esas consultas. Retirarlos cuando ninguna app los use (ver context.md).
"""
import strawberry


@strawberry.type
class WalletBalanceType:
    """Obsoleto: la wallet ya no existe."""
    local: float
    usd: float
