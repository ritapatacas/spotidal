import unittest
from unittest.mock import MagicMock

from spotidal.controller.playlist_controller import PlaylistController


class TestPlaylistController(unittest.TestCase):

    def test_names(self):
        model_mock = MagicMock()
        model_mock.get_playlist_names.return_value = ['playlist1', 'playlist2']
        controller = PlaylistController(model_mock)
        self.assertEqual(controller.names(), ['playlist1', 'playlist2'])

    def test_load(self):
        model_mock = MagicMock()
        model_mock.get_saved_selection.return_value = {'playlist1'}
        controller = PlaylistController(model_mock)
        self.assertEqual(controller.load(), {'playlist1'})

    def test_save(self):
        model_mock = MagicMock()
        controller = PlaylistController(model_mock)
        controller.save({'playlist2'})
        model_mock.save_selection.assert_called_once_with({'playlist2'})

    def test_get_selection(self):
        model_mock = MagicMock()
        model_mock.current_selection = {'playlist1'}
        controller = PlaylistController(model_mock)
        self.assertEqual(controller.get_selection(), {'playlist1'})

    def test_add_to_selection(self):
        model_mock = MagicMock()
        model_mock.current_selection = set()
        controller = PlaylistController(model_mock)
        controller.add_to_selection('playlist2')
        self.assertIn('playlist2', model_mock.current_selection)

    def test_not_selected(self):
        model_mock = MagicMock()
        model_mock.get_playlist_names.return_value = ['playlist1', 'playlist2']
        model_mock.current_selection = {'playlist1'}
        controller = PlaylistController(model_mock)
        self.assertEqual(controller.not_selected(), ['playlist2'])


if __name__ == '__main__':
    unittest.main()
