(ns shop.orders)

(defn cancel [order]
  (assoc order :status :cancelled))
