"""Constantes y errores compartidos del servicio de pedidos."""

VEHICLE_REQUIRED_MESSAGE = (
    "Vincula tu vehículo en Ajustes > Vehículo antes de aceptar pedidos."
)

# Intentos fallidos del código de entrega por pedido antes de bloquearlo
MAX_DELIVERY_CODE_ATTEMPTS = 5

# Comentarios del pedido: antes se aceptaban 200 KB por comentario
MAX_ORDER_COMMENT_CHARS = 1000

# Tope de cantidades: antes se aceptaban 1.000.000.000 unidades (un pedido de $3.850.000.000)
MAX_ITEM_QUANTITY = 50
MAX_ORDER_QUANTITY = 200


class OrderValidationError(ValueError):
    """Business validation error with stable GraphQL error code."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code
