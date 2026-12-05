from src.core.abstract_observable import abstract_observable
from src.core.event_type import event_type
from src.dtos.log_entry_dto import log_entry_dto
from src.logics.observer import observer
from src.logics.storage_manager import storage_manager
from src.models.nomenclature_model import nomenclature_model
from src.models.recipe_model import recipe_model


class recipe_post_processor(abstract_observable):
    """
    Пост-процессор очистки состава рецептов на основе шаблона Наблюдатель.
    При удалении номенклатуры проверяет состав каждого рецепта и удаляет
    соответствующие строки ингредиентов с обязательным логированием операции.
    """

    def __init__(self, storage: storage_manager = None, auto_register: bool = True) -> None:
        """
        Инициализирует пост-процессор рецептов.

        :param storage: Экземпляр хранилища данных (Singleton по умолчанию).
        :param auto_register: Автоматически подписаться на observer при создании.
        """
        self.__storage: storage_manager = storage if storage is not None else storage_manager()
        if auto_register:
            observer.add(self)

    def handler(self, event_types: str, params: object = None) -> None:
        """
        Обрабатывает событие удаления номенклатуры: очищает состав всех рецептов
        от удалённой позиции и публикует событие логирования.

        :param event_types: Строковый тип события.
        :param params: Параметры события (ожидается log_entry_dto).
        """
        if event_types != event_type.crud_delete():
            return

        if not isinstance(params, log_entry_dto):
            return

        if params.entity_type != nomenclature_model.__name__:
            return

        deleted_id = str(params.entity_id).strip()
        if not deleted_id:
            return

        recipes = self.__storage.collection(storage_manager.recipe_key())
        cleaned_recipes = 0
        removed_rows = 0

        for recipe in recipes:
            matching_rows = [
                row
                for row in list(getattr(recipe, "rows", []))
                if str(getattr(getattr(row, "nomenclature", None), "id", "")).strip() == deleted_id
            ]
            if not matching_rows:
                continue

            for row in matching_rows:
                if recipe.remove_row(row):
                    removed_rows += 1

            cleaned_recipes += 1
            observer.create(
                event_type.recipe_cleanup(),
                log_entry_dto(
                    entity_type=recipe_model.__name__,
                    entity_id=str(getattr(recipe, "id", "")),
                    message=(
                        f"Удалена номенклатура id={deleted_id} из состава рецепта "
                        f"'{getattr(recipe, 'name', '')}' (удалено строк: {len(matching_rows)})"
                    ),
                ),
            )

        if cleaned_recipes == 0:
            observer.create(
                event_type.recipe_cleanup(),
                log_entry_dto(
                    entity_type=recipe_model.__name__,
                    entity_id=deleted_id,
                    message=(
                        f"Проверен состав рецептов при удалении номенклатуры id={deleted_id}: "
                        f"совпадений не найдено (удалено строк: {removed_rows})"
                    ),
                ),
            )
